"""Nextcloud WebDAV source for lab recordings: list (PROPFIND), download, and the file state machine.

Only https is used (Basic auth is never sent in clear). The app password is passed to requests as
`auth=` and never appears in a URL, log line, exception message or Telegram text.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import shutil
import sqlite3
import time
import warnings
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urlparse

import requests

from . import db

log = logging.getLogger("cybershorts")

NS_DAV = "{DAV:}"
NS_OC = "{http://owncloud.org/ns}"
MAX_PROPFIND_BYTES = 5 * 1024 * 1024
_PRIVATE_SUFFIXES = (".lan", ".home.lan", ".local")
_PROPFIND_BODY = (
    '<?xml version="1.0"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:prop>'
    "<d:getetag/><d:getcontentlength/><d:getlastmodified/><d:resourcetype/><d:getcontenttype/>"
    "<oc:fileid/></d:prop></d:propfind>"
)


class NextcloudError(Exception):
    """A Nextcloud problem with a user-facing, secret-free message. `kind` is one of
    config, auth, notfound, untrusted, redirect, tls, unreachable, http, data."""

    def __init__(self, message: str, kind: str = "http", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


@dataclass(frozen=True)
class RemoteFile:
    name: str
    size: int | None
    etag: str
    mtime: str
    fileid: str
    content_type: str


@dataclass
class PollResult:
    new: list[int] = field(default_factory=list)
    ready: list[int] = field(default_factory=list)       # became ready in this poll
    changed: list[int] = field(default_factory=list)
    gone: list[int] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)


# --- config / URLs -------------------------------------------------------------

def configured(cfg) -> bool:
    return bool(cfg.get("lab.enabled", True) and cfg.nextcloud_url and cfg.nextcloud_user
                and cfg.nextcloud_app_password)


def base_url(cfg) -> str:
    url = (cfg.nextcloud_url or "").strip()
    if not url.lower().startswith("https://") or not urlparse(url).hostname:
        raise NextcloudError("NEXTCLOUD_URL must start with https:// (Basic auth is never sent in clear)",
                             "config")
    return url.rstrip("/")


def folder_path(cfg) -> str:
    folder = str(cfg.get("lab.folder", "cybershorts-lab") or "").strip("/")
    return ("/remote.php/dav/files/" + quote(cfg.nextcloud_user, safe="") + "/"
            + quote(folder) + "/")


def folder_url(cfg) -> str:
    return base_url(cfg) + folder_path(cfg)


def _is_private_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(_PRIVATE_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(h.strip("[]"))
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def effective_verify(cfg):
    """What to pass as requests `verify=`: a CA bundle path, False (private hosts only) or True."""
    bundle = str(cfg.get("lab.ca_bundle", "") or "").strip()
    if bundle:
        return bundle
    if not cfg.get("lab.verify_tls", False):
        host = urlparse(base_url(cfg)).hostname or ""
        if _is_private_host(host):
            return False
        log.warning("lab.verify_tls: false is ignored for a public host; TLS is verified")
    return True


def _session(cfg) -> requests.Session:
    s = requests.Session()
    s.auth = (cfg.nextcloud_user, cfg.nextcloud_app_password)
    s.trust_env = False
    s.headers["User-Agent"] = "cybershorts"
    return s


def _scrub(cfg, text: str) -> str:
    pw = cfg.nextcloud_app_password or ""
    if pw:
        for variant in {pw, quote(pw, safe=""), quote(pw)}:
            text = text.replace(variant, "***")
    return text


def _short(cfg, e: Exception, limit: int = 200) -> str:
    return _scrub(cfg, f"{type(e).__name__}: {e}").replace("\n", " ")[:limit]


def _wrap_request_error(cfg, e: Exception) -> NextcloudError:
    if isinstance(e, requests.exceptions.SSLError):
        return NextcloudError("TLS certificate rejected; set lab.ca_bundle to your CA file or "
                              "lab.verify_tls: false (private hosts only)", "tls")
    if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
        return NextcloudError("Nextcloud unreachable (connection failed or timed out)", "unreachable")
    return NextcloudError(f"Nextcloud request failed: {_short(cfg, e)}", "http")


def _status_error(status: int, body: str = "") -> NextcloudError | None:
    if status == 207 or status == 200:
        return None
    if status == 401:
        return NextcloudError("Nextcloud login rejected (401): check NEXTCLOUD_USER and the app password",
                              "auth", 401)
    if status == 404:
        return NextcloudError("Nextcloud folder not found (404): share the folder with the bot user "
                              "and check that lab.folder matches its name", "notfound", 404)
    if status == 400:
        hint = ("untrusted domain: add this host to 'trusted_domains' in Nextcloud config.php"
                if "trusted" in body.lower() or "domain" in body.lower() else "bad request")
        return NextcloudError(f"Nextcloud refused the request (400, {hint})", "untrusted", 400)
    if 300 <= status < 400:
        return NextcloudError(f"Nextcloud redirected ({status}): use the final https:// URL "
                              "in NEXTCLOUD_URL", "redirect", status)
    return NextcloudError(f"Nextcloud returned HTTP {status}", "http", status)


# --- listing -----------------------------------------------------------------

def _norm_etag(v: str | None) -> str:
    v = (v or "").strip()
    if v.startswith("W/"):
        v = v[2:]
    return v.strip('"')


def _ignored_name(name: str) -> bool:
    low = name.lower()
    return (name.startswith((".", "~")) or low.endswith(".part") or low.startswith(".~lock")
            or "conflicted copy" in low)


def parse_propfind(xml, folder_path: str, extensions=None) -> list[RemoteFile]:
    """Files directly inside `folder_path` from a PROPFIND multistatus (pure).

    Only 200 propstats count; the folder itself, collections, unsafe names, temp/lock/conflict
    names and (when `extensions` is given) other extensions are skipped."""
    raw = xml.decode("utf-8", "replace") if isinstance(xml, (bytes, bytearray)) else str(xml)
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        raise NextcloudError("Unexpected DTD in PROPFIND response", "data")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise NextcloudError(f"Invalid PROPFIND response ({e})", "data") from None
    exts = {e.lower() for e in extensions} if extensions is not None else None
    base = "/" + unquote(folder_path).strip("/")
    out: list[RemoteFile] = []
    for resp in root.iter(NS_DAV + "response"):
        href_el = resp.find(NS_DAV + "href")
        if href_el is None or not (href_el.text or "").strip():
            continue
        path = unquote(urlparse(href_el.text.strip()).path)
        trimmed = path.rstrip("/")
        if trimmed == base.rstrip("/") or not path.startswith(base.rstrip("/") + "/"):
            continue  # the folder itself (or something outside it)
        name = path[len(base.rstrip("/")) + 1:]
        if name.endswith("/"):
            continue  # collection by href
        props: dict[str, ET.Element] = {}
        is_coll = False
        for ps in resp.findall(NS_DAV + "propstat"):
            st = (ps.findtext(NS_DAV + "status") or "")
            if " 200" not in st:
                continue
            prop = ps.find(NS_DAV + "prop")
            if prop is None:
                continue
            for child in prop:
                props[child.tag] = child
        rt = props.get(NS_DAV + "resourcetype")
        if rt is not None and rt.find(NS_DAV + "collection") is not None:
            is_coll = True
        if is_coll or not props:
            continue
        if not name or "/" in name or "\\" in name or ".." in name or name in (".", "..") \
                or "\x00" in name:
            continue
        if _ignored_name(name):
            continue
        if exts is not None and os.path.splitext(name)[1].lower() not in exts:
            continue
        size_txt = (props[NS_DAV + "getcontentlength"].text or "").strip() \
            if NS_DAV + "getcontentlength" in props else ""
        out.append(RemoteFile(
            name=name,
            size=int(size_txt) if size_txt.isdigit() else None,
            etag=_norm_etag(props[NS_DAV + "getetag"].text) if NS_DAV + "getetag" in props else "",
            mtime=(props[NS_DAV + "getlastmodified"].text or "").strip()
            if NS_DAV + "getlastmodified" in props else "",
            fileid=(props[NS_OC + "fileid"].text or "").strip() if NS_OC + "fileid" in props else "",
            content_type=(props[NS_DAV + "getcontenttype"].text or "").strip()
            if NS_DAV + "getcontenttype" in props else "",
        ))
    return out


def propfind(cfg, session=None) -> list[RemoteFile]:
    """List the lab folder. Raises NextcloudError (secret-free) on any problem."""
    url = folder_url(cfg)
    verify = effective_verify(cfg)
    s = session or _session(cfg)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # InsecureRequestWarning for private-host verify=False
            r = s.request("PROPFIND", url, data=_PROPFIND_BODY,
                          headers={"Depth": "1", "Content-Type": "application/xml"},
                          timeout=(10, 60), allow_redirects=False, stream=True, verify=verify)
            try:
                body = b""
                for chunk in r.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_PROPFIND_BYTES:
                        raise NextcloudError("PROPFIND response too large", "data")
                status = r.status_code
            finally:
                r.close()
    except NextcloudError:
        raise
    except requests.RequestException as e:
        raise _wrap_request_error(cfg, e) from None
    err = _status_error(status, body[:2000].decode("utf-8", "replace"))
    if status == 200:
        err = NextcloudError("Nextcloud answered 200 instead of 207: not a WebDAV endpoint", "http", 200)
    if err:
        raise err
    exts = [str(e) for e in (cfg.get("lab.extensions") or [])]
    # the hrefs carry the whole path, including a subpath such as https://host/nextcloud
    return parse_propfind(body, urlparse(folder_url(cfg)).path, exts)


def download(cfg, rf: RemoteFile, dest, *, max_bytes: int, session=None) -> Path:
    """Stream one file to `dest` via dest.part; verify size and etag; then os.replace."""
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    url = folder_url(cfg) + quote(rf.name)
    verify = effective_verify(cfg)
    s = session or _session(cfg)
    part.parent.mkdir(parents=True, exist_ok=True)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            r = s.get(url, stream=True, timeout=(10, 120), allow_redirects=False, verify=verify)
            try:
                err = _status_error(r.status_code)
                if err:
                    raise err
                hdr_etag = _norm_etag(r.headers.get("ETag"))
                if hdr_etag and rf.etag and hdr_etag != rf.etag:
                    raise NextcloudError("File changed on the server during download (etag mismatch)",
                                         "data")
                clen = r.headers.get("Content-Length", "")
                if clen.isdigit() and int(clen) > max_bytes:
                    raise NextcloudError(f"File larger than the {max_bytes // (1024 * 1024)} MB limit",
                                         "data")
                total = 0
                with open(part, "wb") as fh:
                    for chunk in r.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise NextcloudError(
                                f"File larger than the {max_bytes // (1024 * 1024)} MB limit", "data")
                        fh.write(chunk)
                if rf.size is not None and total != rf.size:
                    raise NextcloudError(
                        f"Download incomplete or changed ({total} of {rf.size} bytes)", "data")
            finally:
                r.close()
        os.replace(part, dest)
    except NextcloudError:
        _rm(part)
        raise
    except requests.RequestException as e:
        _rm(part)
        raise _wrap_request_error(cfg, e) from None
    except OSError as e:
        _rm(part)
        raise NextcloudError(f"Could not write download: {_short(cfg, e)}", "http") from None
    return dest


def _rm(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


# --- state machine -----------------------------------------------------------

def _naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _iso(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


def _parse_ts(s) -> datetime | None:
    try:
        return _naive(datetime.fromisoformat(str(s)))
    except (TypeError, ValueError):
        return None


def human_size(n: int | None) -> str:
    if not n:
        return "unknown size"
    v = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit in ("B", "KB") else f"{v:.1f} {unit}"
        v /= 1024
    return f"{n} B"


def _default_notify(cfg) -> Callable[[str], None]:
    def send(text: str) -> None:
        from . import pipeline
        pipeline._notify(cfg, text)
    return send


def _stem(name: str) -> str:
    return os.path.splitext(name)[0].lower()


def poll(cfg, conn: sqlite3.Connection, files: list[RemoteFile], now: datetime,
         notify: Callable[[str], None] | None = None) -> PollResult:
    """Fold one listing into lab_files. See PLAN-lab.md section 3 for the state table."""
    send = notify or _default_notify(cfg)
    settle = float(cfg.get("lab.settle_seconds", 300) or 0)
    res = PollResult()
    stamp = _iso(now)
    nnow = _naive(now)

    def say(text: str) -> None:
        try:
            send(text)
        except Exception as e:  # a failed notification never breaks polling
            log.warning("lab notify failed: %s", _short(cfg, e))

    # Group by stem; prefer .mp4. Others are duplicates.
    groups: dict[str, list[RemoteFile]] = {}
    for rf in files:
        groups.setdefault(_stem(rf.name), []).append(rf)
    winners: list[RemoteFile] = []
    losers: list[RemoteFile] = []
    for stem, grp in groups.items():
        grp = sorted(grp, key=lambda f: (os.path.splitext(f.name)[1].lower() != ".mp4", f.name))
        winners.append(grp[0])
        losers.extend(grp[1:])
    listed = {f.name for f in files}

    def sibling_blocks(rf: RemoteFile) -> bool:
        for row in db.lab_files(conn, ["done", "processing"]):
            if row["path"] != rf.name and _stem(row["path"]) == _stem(rf.name):
                return True
        return False

    for rf in losers:
        row = db.lab_file_by_path(conn, rf.name)
        if row is None:
            fid = db.lab_file_insert(conn, path=rf.name, fileid=rf.fileid, etag=rf.etag, size=rf.size,
                                     mtime=rf.mtime, status="duplicate", first_seen=stamp,
                                     last_seen=stamp, changed_at=stamp)
            res.duplicates.append(fid)
        elif row["status"] in ("seen", "ready", "gone", "failed", "rejected"):
            db.lab_file_update(conn, row["id"], status="duplicate", last_seen=stamp)
            res.duplicates.append(row["id"])
        else:
            db.lab_file_update(conn, row["id"], last_seen=stamp)

    for rf in winners:
        row = db.lab_file_by_path(conn, rf.name)
        common = dict(fileid=rf.fileid, mtime=rf.mtime, last_seen=stamp)
        if row is None:
            if sibling_blocks(rf):
                fid = db.lab_file_insert(conn, path=rf.name, etag=rf.etag, size=rf.size,
                                         status="duplicate", first_seen=stamp, changed_at=stamp,
                                         **common)
                res.duplicates.append(fid)
                continue
            fid = db.lab_file_insert(conn, path=rf.name, etag=rf.etag, size=rf.size, status="seen",
                                     stable_polls=0, changed_at=stamp, first_seen=stamp, **common)
            res.new.append(fid)
            say(f"📥 found {rf.name}, {human_size(rf.size)}")
            continue
        fid = row["id"]
        status = row["status"]
        same = row["etag"] == rf.etag and row["size"] == rf.size
        if status in ("seen", "ready"):
            if same:
                polls = int(row["stable_polls"] or 0) + 1
                changed_at = _parse_ts(row["changed_at"]) or nnow
                settled = (nnow - changed_at).total_seconds() >= settle
                if status == "seen" and polls >= 1 and settled:
                    db.lab_file_update(conn, fid, stable_polls=polls, status="ready", **common)
                    res.ready.append(fid)
                else:
                    db.lab_file_update(conn, fid, stable_polls=polls, **common)
            else:
                db.lab_file_update(conn, fid, etag=rf.etag, size=rf.size, status="seen",
                                   stable_polls=0, changed_at=stamp, **common)
                res.changed.append(fid)
        elif status == "processing":
            db.lab_file_update(conn, fid, **common)
        elif status in ("done", "rejected", "failed"):
            baseline = row["processed_etag"] or row["etag"]
            if rf.etag != baseline and not row["changed_notified"]:
                db.lab_file_update(conn, fid, changed_notified=1, **common)
                res.changed.append(fid)
                say(f"⚠️ {rf.name} changed since processing, send /lab redo {fid}")
            else:
                db.lab_file_update(conn, fid, **common)
        elif status == "gone":
            if sibling_blocks(rf):
                db.lab_file_update(conn, fid, status="duplicate", **common)
                res.duplicates.append(fid)
                continue
            db.lab_file_update(conn, fid, etag=rf.etag, size=rf.size, status="seen", stable_polls=0,
                               changed_at=stamp, **common)
            res.new.append(fid)
            say(f"📥 found {rf.name}, {human_size(rf.size)}")
        elif status == "duplicate":
            if sibling_blocks(rf):
                db.lab_file_update(conn, fid, **common)
            else:
                db.lab_file_update(conn, fid, etag=rf.etag, size=rf.size, status="seen",
                                   stable_polls=0, changed_at=stamp, **common)
                res.new.append(fid)

    for row in db.lab_files(conn, ["seen", "ready"]):
        if row["path"] not in listed:
            db.lab_file_update(conn, row["id"], status="gone", error="removed from the share")
            res.gone.append(row["id"])
    return res


def start_processing(conn: sqlite3.Connection, file_id: int) -> None:
    """Mark a file processing and count the attempt (helper for lab.process_next)."""
    row = db.lab_file_get(conn, file_id)
    db.lab_file_update(conn, file_id, status="processing", attempts=int(row["attempts"] or 0) + 1)


def recover_stale(conn: sqlite3.Connection) -> list[int]:
    """Files left in 'processing' by a crashed job: back to ready if attempts < 2, else failed."""
    out: list[int] = []
    for row in db.lab_files(conn, ["processing"]):
        if int(row["attempts"] or 0) < 2:
            db.lab_file_update(conn, row["id"], status="ready")
        else:
            db.lab_file_update(conn, row["id"], status="failed",
                               error="interrupted twice while processing; send /lab redo to retry")
        out.append(row["id"])
    return out


def next_ready(conn: sqlite3.Connection):
    rows = db.lab_files(conn, ["ready"])
    return rows[0] if rows else None


def redo(conn: sqlite3.Connection, ref):
    """Requeue a file by id or 'last'. Returns the updated row, or None if not found/busy."""
    ref = str(ref or "last").strip().lower()
    row = None
    if ref == "last":
        # the newest finished one (polls rewrite updated_at, so that is no guide)
        rows = [r for r in db.lab_files(conn, ["done", "rejected", "failed"])]
        row = max(rows, key=lambda r: (r["processed_at"] or "", r["id"])) if rows else None
    elif ref.lstrip("#").isdigit():
        row = db.lab_file_get(conn, int(ref.lstrip("#")))
    if row is None or row["status"] == "processing":
        return None
    db.lab_file_update(conn, row["id"], status="seen", stable_polls=1, attempts=0, error=None,
                       changed_notified=0)
    return db.lab_file_get(conn, row["id"])


# --- misc --------------------------------------------------------------------

def request_check(cfg) -> Path:
    """Ask the lab job to run now: touch data/lab.request (a systemd .path unit watches it)."""
    p = cfg.path("lab.request")
    p.write_text(datetime.now(timezone.utc).isoformat(timespec="seconds"), encoding="utf-8")
    return p


def free_space_ok(cfg, size: int) -> bool:
    need = int(size or 0) + int(cfg.get("lab.min_free_mb", 2048) or 0) * 1024 * 1024
    try:
        return shutil.disk_usage(cfg.path("work")).free >= need
    except OSError:
        return False


def cleanup_work(cfg, days: float) -> int:
    """Remove work/lab_* leftovers older than `days`. Returns how many entries were removed."""
    cutoff = time.time() - float(days) * 86400
    n = 0
    for p in cfg.path("work").glob("lab_*"):
        try:
            if p.stat().st_mtime >= cutoff:
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
            n += 1
        except OSError:
            continue
    return n
