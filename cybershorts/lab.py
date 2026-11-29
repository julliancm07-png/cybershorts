"""Lab walkthrough orchestrator: poll the Nextcloud share, then turn one ready recording into a review draft.

`run()` is the job entry point (scripts/lab.py poll). It polls, takes the draft lock without waiting and
processes at most one recording per run. `process_next()` assumes the caller holds the lock.

Order of a job: recover stale -> re-confirm the file on the server -> checks (extension, size, disk) ->
download -> probe -> length/audio checks -> audio clean-up + silence/freeze cuts -> transcribe the CUT audio
-> safety scan -> metadata -> intro/outro mix -> final encode -> thumbnail, SRT, preview -> kind='lab' draft
(only now) -> review message -> file done. Temps live under work/lab_{lab_id}_* and are always removed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, lab_captions, lab_edit, lab_meta, lab_publish, lab_render, lab_safety, lab_source, pipeline
from .config import Config

log = logging.getLogger("cybershorts")

KV_FAILURES = "lab_poll_failures"
KV_BACKOFF = "lab_auth_backoff_until"
KV_LAST_ERROR = "lab_last_poll_error"
AUTH_BACKOFF_HOURS = 6
EXIT_OK, EXIT_FAIL = 0, 1


class Reject(Exception):
    """The recording cannot be processed (not a bug): the message goes to Telegram and the file is 'rejected'."""


class Requeue(Exception):
    """A transient download problem (connection dropped, HTTP 5xx): the file goes back to 'ready'."""


STOPPED_NOTE = "stopped (timeout or shutdown) \u2014 /lab redo to retry"
SCHEDULED_TIMERS = (("cybershorts-draft.timer", "draft"), ("cybershorts-recap.timer", "recap"))
_EXT_OK = re.compile(r"^\.[a-z0-9]{1,5}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _notify(cfg: Config, text: str) -> None:
    try:
        pipeline._notify(cfg, text)
    except Exception as e:  # noqa: BLE001 - a notification never breaks a job
        log.warning("lab notify failed: %s", type(e).__name__)


def _mmss(sec: float) -> str:
    sec = max(0, int(round(sec)))
    return f"{sec // 60}:{sec % 60:02d}"


def _conn(cfg: Config):
    conn = db.connect(cfg)
    db.init(conn)
    return conn


def _stem(name: str) -> str:
    return os.path.splitext(os.path.basename(name))[0]


# --- polling --------------------------------------------------------------------

def poll_once(cfg: Config) -> lab_source.PollResult:
    """One PROPFIND folded into lab_files. Raises lab_source.NextcloudError (secret-free message)."""
    files = lab_source.propfind(cfg)
    conn = _conn(cfg)
    try:
        return lab_source.poll(cfg, conn, files, _now(), notify=lambda t: _notify(cfg, t))
    finally:
        conn.close()


# --- processing -----------------------------------------------------------------

def _temps(cfg: Config, lab_id: int) -> list[Path]:
    return sorted(cfg.path("work").glob(f"lab_{lab_id}_*"))


def _remove(p: Path) -> None:
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def _set(cfg: Config, lab_id: int, **fields) -> None:
    conn = db.connect(cfg)
    try:
        db.lab_file_update(conn, lab_id, **fields)
    finally:
        conn.close()


def _confirm_remote(cfg: Config, row) -> lab_source.RemoteFile | None:
    """Re-list the share and return the file if it is still there unchanged; else requeue it and return None."""
    files = lab_source.propfind(cfg)
    rf = next((f for f in files if f.name == row["path"]), None)
    if rf is None:
        _set(cfg, row["id"], status="gone", error="removed from the share")
        return None
    if rf.etag != row["etag"] or rf.size != row["size"]:
        _set(cfg, row["id"], status="seen", stable_polls=0, etag=rf.etag, size=rf.size,
             changed_at=_now().isoformat(timespec="seconds"))
        return None
    return rf


def _ocr_flags(cfg: Config, src: Path, work: Path, prefix: str, warns: list[str]) -> list[dict]:
    """Optional on-screen text scan (lab_ocr, T11). Skipped when off or the module is not installed."""
    if not cfg.get("lab.ocr_check", False):
        return []
    try:
        from . import lab_ocr  # type: ignore[attr-defined]
    except ImportError:
        return []
    try:
        if hasattr(lab_ocr, "available") and not lab_ocr.available():
            warns.append("⚠️ OCR check skipped: tesseract is not installed")
            return []
        return list(lab_ocr.scan(cfg, src, work=work, prefix=prefix) or [])
    except Exception as e:  # noqa: BLE001
        log.warning("lab OCR check failed: %s", type(e).__name__)
        warns.append("⚠️ OCR check failed, scrub the video yourself")
        return []


def _maybe_short(cfg: Config, draft_id: int, meta: dict, final: Path, segments: list, intro_s: float) -> None:
    """Optional vertical Short from the best span (lab_short, T10). Never affects the lab draft."""
    if not (cfg.get("lab.make_short", False) and meta.get("short_span")):
        return
    try:
        from . import lab_short  # type: ignore[attr-defined]
    except ImportError:
        return
    try:
        lab_short.make(cfg, draft_id, meta["short_span"], final, segments, intro_s)
    except Exception as e:  # noqa: BLE001
        log.warning("lab short failed: %s", type(e).__name__)


def _source_note(p: lab_edit.Probe) -> str:
    codec = (p.vcodec or "").lower()
    if codec and codec not in ("h264", "avc1"):
        return f"Source video is {codec}, not H.264: check the quality."
    return ""


def _edit_audio(cfg: Config, src: Path, p: lab_edit.Probe, work: Path, prefix: str):
    """Clean the audio, find silences/stills and cut. Returns (ranges, cut_wav)."""
    long_t = int(cfg.get("lab.render_timeout", 5400) or 5400)
    clean = work / f"{prefix}_clean.wav"
    measured = None
    try:
        err = lab_edit.run_ff(lab_edit.audio_measure_cmd(cfg, src, p), timeout=1800, what="loudness measure",
                              stderr=True)
        measured = lab_edit.parse_loudnorm(err)
    except (RuntimeError, ValueError) as e:
        log.warning("loudness measurement unavailable (%s); single-pass loudnorm", type(e).__name__)
    lab_edit.run_ff(lab_edit.audio_clean_cmd(cfg, src, p, measured, clean), timeout=1800, what="audio clean-up")
    trim = bool(cfg.get("lab.trim_silence", True))
    silences: list = []
    freezes = None
    if trim:
        err = lab_edit.run_ff(lab_edit.silence_cmd(cfg, clean), timeout=1800, what="silence detection",
                              stderr=True)
        silences = lab_edit.parse_silences(err, p.duration)
        if cfg.get("lab.static_only", True) and silences:
            try:
                err = lab_edit.run_ff(lab_edit.freeze_cmd(cfg, src), timeout=min(long_t, 3600),
                                      what="still-picture detection", stderr=True)
                freezes = lab_edit.parse_freezes(err, p.duration)
            except RuntimeError as e:
                log.warning("freeze detection failed (%s); no silence will be cut", type(e).__name__)
                freezes = []
    ranges = lab_edit.plan_cuts(cfg, p.duration, silences, freezes)
    if not ranges:
        raise Reject("nothing left after cutting")
    cut = work / f"{prefix}_cut.wav"
    lab_edit.run_ff(lab_edit.audio_cut_cmd(cfg, clean, ranges, cut), timeout=1800, what="audio cut")
    _remove(clean)
    return ranges, cut


def scrub_segments(cfg: Config, segments: list[dict]) -> list[dict]:
    """Segments safe for the public caption track: secrets, public hosts, emails and phone numbers spoken in a
    segment are replaced; such a segment's words are respread evenly over its time span. Untouched segments
    pass through as they are."""
    allowed = list(cfg.get("lab.allowed_domains", []) or [])
    out: list[dict] = []
    for seg in segments or []:
        text = str(seg.get("text", ""))
        clean = lab_safety.scrub_text(text, allowed_domains=allowed)
        if clean == text:
            out.append(seg)
            continue
        toks = clean.split()
        try:
            a, b = float(seg.get("start", 0.0)), float(seg.get("end", 0.0))
        except (TypeError, ValueError):
            a = b = 0.0
        step = max(b - a, 0.0) / len(toks) if toks else 0.0
        out.append({**seg, "text": clean,
                    "words": [{"start": a + i * step, "end": a + (i + 1) * step, "word": t}
                              for i, t in enumerate(toks)]})
    return out


def _process(cfg: Config, row, rf: lab_source.RemoteFile) -> int:
    """The job proper. Returns the draft id; raises Reject for refusals."""
    lab_id = int(row["id"])
    name = row["path"]
    work = cfg.path("work")
    prefix = f"lab_{lab_id}"
    ext = os.path.splitext(name)[1].lower()
    allowed_ext = [str(e).lower() for e in (cfg.get("lab.extensions") or [])]
    if allowed_ext and ext not in allowed_ext:
        raise Reject(f"unsupported file type {ext or '(none)'}")
    if not _EXT_OK.match(ext):   # the local file name is built from this; never trust the remote name
        raise Reject(f"unsupported file type {ext[:12] or '(none)'}")
    max_mb = int(cfg.get("lab.max_mb", 4000) or 0)
    size = int(rf.size or 0)
    if max_mb and size > max_mb * 1024 * 1024:
        raise Reject(f"file is {lab_source.human_size(size)}, over the {max_mb} MB limit")
    if not lab_source.free_space_ok(cfg, size):
        raise Reject(f"not enough free disk space for {lab_source.human_size(size)} "
                     f"(lab.min_free_mb {cfg.get('lab.min_free_mb', 2048)})")

    src = work / f"{prefix}_src{ext}"
    try:
        lab_source.download(cfg, rf, src, max_bytes=max_mb * 1024 * 1024 if max_mb else size + 1)
    except lab_source.NextcloudError as e:
        if e.kind == "unreachable" or (e.kind == "http" and (e.status or 0) >= 500):
            raise Requeue(str(e)) from None
        raise

    p = lab_edit.probe(src, cfg)
    max_min = float(cfg.get("lab.max_minutes", 20) or 0)
    if max_min and p.duration > max_min * 60:
        raise Reject(f"recording is {_mmss(p.duration)} long, over the {max_min:g} minute limit")
    if not p.has_audio:
        raise Reject("recording has no audio track")
    _notify(cfg, f"Lab: processing {name} ({_mmss(p.duration)}, ~{max(5, int(p.duration / 60 * 2.5))} min)")

    ranges, cut_wav = _edit_audio(cfg, src, p, work, prefix)
    tm = lab_edit.TimeMap(ranges, p.duration)
    edited = tm.duration

    segments = lab_captions.transcribe(cfg, cut_wav)
    if not segments or not any(str(s.get("text", "")).strip() for s in segments):
        raise Reject("no speech found in the recording")
    flags = lab_safety.scan_transcript(segments, cfg)
    intro_s, outro_s = lab_edit.edit_seconds(cfg)
    for f in flags:   # segment times are on the edited timeline; the video starts with the intro
        f["t"] = round(float(f.get("t") or 0.0) + intro_s, 3)
    public_segments = scrub_segments(cfg, segments)   # what the public caption track may carry
    total = lab_render.final_seconds(cfg, ranges)
    meta = lab_meta.write_meta(cfg, segments, edited, intro_s=intro_s, total=total, name=_stem(name))
    warns = list(meta.get("warnings") or [])
    flags += _ocr_flags(cfg, src, work, prefix, warns)

    mix = work / f"{prefix}_mix.wav"
    kit = lab_edit.kit_audio(cfg)
    lab_edit.run_ff(lab_edit.mix_cmd(cfg, cut_wav, intro_s, outro_s, mix, theme=kit.get("theme"),
                                     sting=kit.get("sting"), bed=kit.get("bed")), timeout=600, what="audio mix")
    final = work / f"{prefix}_final.mp4"
    lab_render.render_final(cfg, src, p, ranges, mix, final, title=meta["title"], work=work,
                            prefix=f"{prefix}_card")
    _remove(src)
    _remove(cut_wav)

    thumb = work / f"{prefix}_thumb.jpg"
    th = lab_render.render_thumbnail(cfg, final, float(meta.get("thumbnail_at") or 0), meta["thumbnail_text"],
                                     work, thumb)
    srt = work / f"{prefix}.srt"
    cues = lab_captions.build_cues(public_segments, offset=intro_s)
    if cues:
        srt.write_text(lab_captions.format_srt(cues), encoding="utf-8")
    preview = work / f"{prefix}_preview.mp4"
    try:
        pv = lab_render.render_preview(cfg, final, preview, total)
    except Exception as e:  # noqa: BLE001 - the review falls back to a text message
        log.warning("lab preview failed: %s", pipeline._short_error(cfg, e))
        pv = None
        warns.append("⚠️ preview failed, check the full video on the server")

    chapters = [{"start_seconds": int(s), "title": t} for s, t in (meta.get("chapters") or [])]
    data = {
        "title": meta["title"],
        "description": lab_meta.build_description(cfg, meta, meta.get("chapters") or []),
        "tags": list(meta.get("tags") or []),
        "hashtags": list(meta.get("hashtags") or []),
        "first_comment": meta.get("first_comment", "") if cfg.get("lab.first_comment", True) else "",
        "chapters": chapters,
        "thumbnail_text": meta.get("thumbnail_text", ""),
        "warnings": warns,
        "flags": flags,
        "duration": round(total, 2),
        "edited_duration": round(edited, 2),
        "cut_seconds": round(tm.removed, 2),
        "source_note": _source_note(p),
        "lab_file_id": lab_id,
        "source_name": name,
    }
    conn = db.connect(cfg)
    try:
        draft_id = db.create_draft(conn, f"lab:{lab_id}:{str(rf.etag)[:12]}", "rendered", json.dumps(data),
                                   kind="lab")
        videos = cfg.path("videos", f"draft_{draft_id}.mp4")
        files = {
            final: videos,
            thumb: cfg.path("work", f"draft_{draft_id}_thumb.jpg"),
            srt: cfg.path("work", f"draft_{draft_id}.srt"),
        }
        if pv:
            files[preview] = cfg.path("work", f"draft_{draft_id}_preview.mp4")
        try:
            for a, b in files.items():
                if a.exists():
                    os.replace(a, b)
            db.update_draft(conn, draft_id, video_path=str(videos))
        except Exception:
            db.update_draft(conn, draft_id, status="failed", error="could not store the rendered files")
            raise
    finally:
        conn.close()

    thumb_final = files[thumb] if th and files[thumb].exists() else None
    try:
        mid = lab_publish.send_review(cfg, draft_id, data, files.get(preview) if pv else None, thumb_final,
                                      str(videos))
        if mid:
            pipeline._save_fields(cfg, draft_id, tg_message_id=mid)
    except Exception as e:  # noqa: BLE001 - the draft exists; /status and the stuck check can find it
        log.warning("lab review send failed: %s", pipeline._short_error(cfg, e))
        _notify(cfg, f"Lab draft {draft_id} is ready but the review message failed: "
                     f"{pipeline._short_error(cfg, e, 120)}")
    _maybe_short(cfg, draft_id, meta, videos, public_segments, intro_s)
    _set(cfg, lab_id, status="done", processed_etag=rf.etag, draft_id=draft_id, error=None)
    return draft_id


def _failed(cfg: Config, lab_id: int, name: str, e: Exception) -> str:
    msg = pipeline._short_error(cfg, e, 300)
    log.error("lab processing failed for %s", name, exc_info=e)
    _set(cfg, lab_id, status="failed", error=msg)
    _notify(cfg, f"Lab: failed {name}: {pipeline._short_error(cfg, e, 200)}. Send /lab redo {lab_id} to retry.")
    return "failed"


def _process_next(cfg: Config) -> tuple[int | None, str]:
    """(draft id or None, outcome) with outcome in none, done, rejected, failed, changed, requeued."""
    conn = _conn(cfg)
    try:
        for fid in lab_source.recover_stale(conn):
            row = db.lab_file_get(conn, fid)
            if row["status"] == "failed":
                _notify(cfg, f"Lab: {row['path']} failed: {row['error']}")
        row = lab_source.next_ready(conn)
        if row is None:
            return None, "none"
        lab_id = int(row["id"])
    finally:
        conn.close()

    try:
        rf = _confirm_remote(cfg, row)
    except lab_source.NextcloudError as e:
        log.warning("lab: could not confirm %s: %s", row["path"], e)
        return None, "none"
    if rf is None:
        return None, "changed"

    conn = db.connect(cfg)
    try:
        lab_source.start_processing(conn, lab_id)
    finally:
        conn.close()
    name = row["path"]
    try:
        draft_id = _process(cfg, row, rf)
        return draft_id, "done"
    except Reject as e:
        _set(cfg, lab_id, status="rejected", error=str(e)[:500])
        _notify(cfg, f"Lab: rejected {name}: {e}")
        return None, "rejected"
    except Requeue as e:
        conn = db.connect(cfg)
        try:
            attempts = int(db.lab_file_get(conn, lab_id)["attempts"] or 0)
        finally:
            conn.close()
        if attempts < 2:
            log.warning("lab: download of %s interrupted (%s); back in the queue", name, e)
            _set(cfg, lab_id, status="ready", error=None)
            return None, "requeued"
        return None, _failed(cfg, lab_id, name, e)
    except Exception as e:  # noqa: BLE001
        return None, _failed(cfg, lab_id, name, e)
    except BaseException:
        # SIGTERM (timeout or shutdown) / Ctrl-C: a run that gets killed once would likely be killed again,
        # so the file is not requeued; the owner decides with /lab redo
        _set(cfg, lab_id, status="failed", error=STOPPED_NOTE)
        _notify(cfg, f"Lab: {name} {STOPPED_NOTE.replace('/lab redo to retry', f'send /lab redo {lab_id} to retry')}")
        raise
    finally:
        for p in _temps(cfg, lab_id):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                _remove(p)


def process_next(cfg: Config) -> int | None:
    """Process the oldest ready recording. Caller holds draft_lock. Returns the new draft id, else None."""
    return _process_next(cfg)[0]


# --- job entry point --------------------------------------------------------------

def _poll_failed(cfg: Config, e: lab_source.NextcloudError, on_demand: bool) -> int:
    conn = _conn(cfg)
    try:
        if e.kind == "auth":
            if not on_demand:
                until = (_now() + timedelta(hours=AUTH_BACKOFF_HOURS)).isoformat(timespec="seconds")
                db.kv_set(conn, KV_BACKOFF, until)
            _notify(cfg, f"Lab: Nextcloud rejected the login ({e}). Check NEXTCLOUD_USER / "
                         f"NEXTCLOUD_APP_PASSWORD; polling paused for {AUTH_BACKOFF_HOURS} h "
                         "(/lab check retries now).")
            return EXIT_FAIL
        if e.kind == "unreachable":
            n = int(db.kv_get(conn, KV_FAILURES, "0") or 0) + 1
            db.kv_set(conn, KV_FAILURES, str(n))
            threshold = int(cfg.get("lab.poll_alert_after", 4) or 4)
            log.warning("lab: Nextcloud unreachable (%d in a row): %s", n, e)
            if n < threshold:
                return EXIT_OK
            if n == threshold:
                _notify(cfg, f"Lab: Nextcloud has been unreachable for {n} polls in a row: {e}")
            return EXIT_FAIL
        msg = str(e)
        if db.kv_get(conn, KV_LAST_ERROR) != msg:
            db.kv_set(conn, KV_LAST_ERROR, msg)
            _notify(cfg, f"Lab: {msg}")
        log.error("lab poll failed (%s): %s", e.kind, e)
        return EXIT_FAIL
    finally:
        conn.close()


def _parse_elapse(text: str, now: datetime) -> datetime | None:
    """`systemctl show -p NextElapseUSecRealtime --value` -> aware datetime, or None (unset / unparsable).
    systemd prints e.g. 'Mon 2026-11-30 08:15:00 EST' in the host's local time."""
    t = (text or "").strip()
    if not t or t.lower() in ("n/a", "0"):
        return None
    if t.isdigit():   # microseconds since the epoch
        return datetime.fromtimestamp(int(t) / 1e6, tz=timezone.utc)
    m = re.search(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*([A-Za-z]{2,5}|[+-]\d{2}:?\d{2})?", t)
    if not m:
        return None
    try:
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    zone = m.group(3) or ""
    if zone.upper() in ("UTC", "GMT", "Z"):
        return dt.replace(tzinfo=timezone.utc)
    if re.fullmatch(r"[+-]\d{2}:?\d{2}", zone):
        sign = -1 if zone[0] == "-" else 1
        digits = zone[1:].replace(":", "")
        return dt.replace(tzinfo=timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))))
    try:
        return dt.astimezone()   # naive = the host's local time, which is what systemctl prints
    except (OverflowError, OSError, ValueError):
        return None


def _next_elapse(unit: str, now: datetime) -> datetime | None:
    """When a timer next fires, or None when that cannot be told (no systemctl, not a timer, odd output)."""
    try:
        r = subprocess.run(["systemctl", "show", unit, "-p", "NextElapseUSecRealtime", "--value"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return _parse_elapse(r.stdout, now)
    except Exception:  # noqa: BLE001 - fail open
        return None


def quiet_before_job(cfg: Config) -> str | None:
    """'draft' or 'recap' when that scheduled job starts within lab.quiet_before_jobs_minutes, else None.
    A multi-hour lab render would hold the draft lock past the job's start, so the lab waits instead."""
    minutes = float(cfg.get("lab.quiet_before_jobs_minutes", 120) or 0)
    if minutes <= 0:
        return None
    now = _now()
    for unit, label in SCHEDULED_TIMERS:
        nxt = _next_elapse(unit, now)
        if nxt is not None and timedelta(0) < nxt - now <= timedelta(minutes=minutes):
            return label
    return None


def _consume_request(cfg: Config) -> bool:
    """Delete data/lab.request (it re-triggers the path unit while it exists); True if it was there."""
    req = cfg.path("lab.request")
    requested = req.exists()
    try:
        req.unlink(missing_ok=True)
    except OSError:
        pass
    return requested


def run(cfg: Config, *, on_demand: bool = False) -> int:
    """The lab job. Returns the process exit code (0 ok/nothing to do, 1 problem worth an alert)."""
    requested = _consume_request(cfg)   # first, so a leftover file cannot re-trigger the path unit in a loop
    if not lab_source.configured(cfg):
        log.info("Lab walkthroughs are not configured (lab.enabled / NEXTCLOUD_URL, _USER, _APP_PASSWORD)")
        return EXIT_OK
    on_demand = on_demand or requested

    conn = _conn(cfg)
    try:
        until = db.kv_get(conn, KV_BACKOFF)
    finally:
        conn.close()
    if not on_demand and until:
        try:
            if _now() < datetime.fromisoformat(until).replace(tzinfo=timezone.utc):
                log.info("lab: polling paused after a login failure until %s", until)
                return EXIT_OK
        except ValueError:
            pass

    try:
        poll_once(cfg)
    except lab_source.NextcloudError as e:
        return _poll_failed(cfg, e, on_demand)
    conn = _conn(cfg)
    try:
        db.kv_set(conn, KV_FAILURES, "0")
        db.kv_set(conn, KV_LAST_ERROR, "")
        db.kv_set(conn, KV_BACKOFF, "")
    finally:
        conn.close()

    job = quiet_before_job(cfg)
    if job:
        conn = _conn(cfg)
        try:
            waiting = bool(db.lab_files(conn, ["ready", "processing"]))
        finally:
            conn.close()
        log.info("lab: the %s job starts within %s minutes; processing waits until after it", job,
                 cfg.get("lab.quiet_before_jobs_minutes", 120))
        if waiting and on_demand:
            _notify(cfg, f"Lab: waiting until after the scheduled {job}, then the recording is processed.")
        outcome = "none"
    else:
        outcome = None
    try:
        if outcome is None:
            with pipeline.draft_lock(cfg, blocking=False):
                _draft, outcome = _process_next(cfg)
    except pipeline.Busy:
        log.info("lab: another draft job holds the lock; the next poll retries")
        return EXIT_OK
    try:
        lab_source.cleanup_work(cfg, float(cfg.get("cleanup.keep_days", 7)))
    except Exception as e:  # noqa: BLE001
        log.warning("lab work cleanup failed: %s", type(e).__name__)
    return EXIT_FAIL if outcome == "failed" else EXIT_OK


# --- bot helpers ------------------------------------------------------------------

def status_text(cfg: Config) -> str:
    """Plain-text summary for /lab status (caller escapes it)."""
    if not lab_source.configured(cfg):
        return "Lab walkthroughs are not configured (set NEXTCLOUD_URL, NEXTCLOUD_USER, NEXTCLOUD_APP_PASSWORD)."
    conn = _conn(cfg)
    try:
        rows = [r for r in db.lab_files(conn) if r["status"] != "duplicate"]
        fails = db.kv_get(conn, KV_FAILURES, "0") or "0"
        until = db.kv_get(conn, KV_BACKOFF) or ""
    finally:
        conn.close()
    lines = [f"Lab share: {cfg.get('lab.folder', 'cybershorts-lab')}"]
    if until:
        lines.append(f"Login failed; polling paused until {until} UTC (/lab check retries now)")
    if fails != "0":
        lines.append(f"Poll failures in a row: {fails}")
    if not rows:
        lines.append("No recordings seen yet.")
    for r in rows[-8:]:
        extra = f" draft #{r['draft_id']}" if r["draft_id"] else ""
        if r["error"] and r["status"] in ("failed", "rejected", "gone"):
            extra += f" ({str(r['error'])[:80]})"
        lines.append(f"#{r['id']} {r['status']}  {r['path']}{extra}")
    return "\n".join(lines)


def redo(cfg: Config, ref=None) -> str:
    """Requeue a recording ('last' or an id) and return a message. The caller then requests a check."""
    conn = _conn(cfg)
    try:
        row = lab_source.redo(conn, ref or "last")
    finally:
        conn.close()
    if row is None:
        return "No such recording, or it is being processed right now."
    return f"Requeued #{row['id']} {row['path']}; it runs on the next check."
