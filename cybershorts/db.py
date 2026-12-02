"""SQLite schema and helpers."""
from __future__ import annotations

import calendar
import sqlite3
import time
from typing import Any, Iterable

from .config import Config

SCHEMA = """
CREATE TABLE IF NOT EXISTS stories(
  url TEXT PRIMARY KEY, title TEXT, source TEXT, published TEXT, summary TEXT,
  seen_at TEXT, used INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS drafts(
  id INTEGER PRIMARY KEY, story_url TEXT, status TEXT, data_json TEXT,
  audio_path TEXT, video_path TEXT, tg_message_id INTEGER, youtube_id TEXT,
  tiktok_publish_id TEXT, error TEXT, created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS kev_seen(cve_id TEXT PRIMARY KEY, date_added TEXT, seen_at TEXT);
CREATE TABLE IF NOT EXISTS urgency(url TEXT PRIMARY KEY, score INTEGER, scored_at TEXT);
CREATE TABLE IF NOT EXISTS cve_used(cve_id TEXT PRIMARY KEY, draft_id INTEGER, used_at TEXT);
CREATE TABLE IF NOT EXISTS video_stats(
  youtube_id TEXT PRIMARY KEY, draft_id INTEGER, views INTEGER, likes INTEGER, comments INTEGER,
  avg_view_pct REAL, avg_view_sec REAL, fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS relevance(
  url TEXT PRIMARY KEY, score INTEGER, who TEXT, big INTEGER, version TEXT, scored_at TEXT
);
"""

# lab_files table (Nextcloud lab recordings). Run by migrate(); idempotent.
LAB_FILES_DDL = """
CREATE TABLE IF NOT EXISTS lab_files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, fileid TEXT, etag TEXT, size INTEGER, mtime TEXT,
  stable_polls INTEGER DEFAULT 0, changed_at TEXT, status TEXT DEFAULT 'seen', draft_id INTEGER,
  processed_etag TEXT, changed_notified INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, error TEXT,
  first_seen TEXT, last_seen TEXT, updated_at TEXT, processed_at TEXT);
CREATE INDEX IF NOT EXISTS idx_lab_files_status ON lab_files(status, first_seen);
"""

# Columns added to `drafts` in v3. migrate() adds whichever are missing, so it is safe to run repeatedly
# and on databases created with the v2 schema (existing rows get the default).
V3_DRAFT_COLUMNS = {
    "kind": "TEXT DEFAULT 'regular'",
    "series": "TEXT",
    "yt_comment_id": "TEXT",
}

# Growth v1 columns (episode number within a series, consumer relevance score).
GROWTH_DRAFT_COLUMNS = {
    "episode": "INTEGER",
    "consumer_score": "INTEGER",
}

# Columns added to `drafts` for lab walkthroughs (caption track id on YouTube).
LAB_DRAFT_COLUMNS = {
    "yt_caption_id": "TEXT",
}

DRAFT_FIELDS = {
    "story_url", "status", "data_json", "audio_path", "video_path", "tg_message_id",
    "youtube_id", "tiktok_publish_id", "error", "kind", "series", "yt_comment_id",
    "episode", "consumer_score", "yt_caption_id",
}

# Draft kinds that are not regular news Shorts: weekly recaps, lab walkthroughs and lab Shorts.
NON_NEWS_KINDS = ("recap", "lab", "lab_short")


def news_kind_sql(alias: str = "") -> str:
    """SQL condition: the draft is a regular news Short (kind not in NON_NEWS_KINDS).
    alias is the table alias prefix without the dot, e.g. "d" for d.kind."""
    prefix = f"{alias}." if alias else ""
    kinds = ",".join(f"'{k}'" for k in NON_NEWS_KINDS)
    return f"COALESCE({prefix}kind,'regular') NOT IN ({kinds})"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def connect(cfg: Config) -> sqlite3.Connection:
    conn = sqlite3.connect(str(cfg.path("cybershorts.db")), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """Add v3, growth and lab columns to `drafts` that are missing, and create lab_files. Idempotent."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(drafts)").fetchall()}
    for name, ddl in {**V3_DRAFT_COLUMNS, **GROWTH_DRAFT_COLUMNS, **LAB_DRAFT_COLUMNS}.items():
        if name in have:
            continue
        try:
            conn.execute(f"ALTER TABLE drafts ADD COLUMN {name} {ddl}")
        except sqlite3.OperationalError as e:
            # Another process added it between our PRAGMA and ALTER.
            if "duplicate column name" not in str(e):
                raise
    conn.execute("CREATE INDEX IF NOT EXISTS idx_drafts_series ON drafts(series, id)")
    for stmt in LAB_FILES_DDL.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    have_lab = {r[1] for r in conn.execute("PRAGMA table_info(lab_files)").fetchall()}
    if "processed_at" not in have_lab:  # older databases
        try:
            conn.execute("ALTER TABLE lab_files ADD COLUMN processed_at TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise
    conn.commit()


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.commit()


def upsert_story(conn: sqlite3.Connection, url: str, title: str, source: str,
                 published: str | None, summary: str) -> None:
    conn.execute(
        """INSERT INTO stories(url,title,source,published,summary,seen_at,used)
           VALUES(?,?,?,?,?,?,0)
           ON CONFLICT(url) DO UPDATE SET title=excluded.title, source=excluded.source,
             published=excluded.published, summary=excluded.summary""",
        (url, title, source, published, summary, _now()),
    )
    conn.commit()


def story_seen(conn: sqlite3.Connection, url: str) -> bool:
    return conn.execute("SELECT 1 FROM stories WHERE url=?", (url,)).fetchone() is not None


def story_used(conn: sqlite3.Connection, url: str) -> bool:
    r = conn.execute("SELECT used FROM stories WHERE url=?", (url,)).fetchone()
    return bool(r and r["used"])


def mark_used(conn: sqlite3.Connection, url: str) -> None:
    conn.execute("UPDATE stories SET used=1 WHERE url=?", (url,))
    conn.commit()


def recent_used_titles(conn: sqlite3.Connection, n: int = 10) -> list[str]:
    rows = conn.execute(
        "SELECT title FROM stories WHERE used=1 ORDER BY seen_at DESC, rowid DESC LIMIT ?", (n,)
    ).fetchall()
    return [r["title"] for r in rows]


def create_draft(conn: sqlite3.Connection, story_url: str, status: str, data_json: str,
                 audio_path: str | None = None, *, kind: str = "regular",
                 series: str | None = None) -> int:
    now = _now()
    cur = conn.execute(
        "INSERT INTO drafts(story_url,status,data_json,audio_path,created_at,updated_at,kind,series)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (story_url, status, data_json, audio_path, now, now, kind, series),
    )
    conn.commit()
    return int(cur.lastrowid)


def update_draft(conn: sqlite3.Connection, draft_id: int, **fields: Any) -> None:
    if not fields:
        return
    bad = set(fields) - DRAFT_FIELDS
    if bad:
        raise ValueError(f"Unknown draft fields: {sorted(bad)}")
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE drafts SET {sets}, updated_at=? WHERE id=?",
                 (*fields.values(), _now(), draft_id))
    conn.commit()


def get_draft(conn: sqlite3.Connection, draft_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()


def recent_drafts(conn: sqlite3.Connection, n: int = 5) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM drafts ORDER BY id DESC LIMIT ?", (n,)).fetchall()


def count_drafts_since(conn: sqlite3.Connection, since_iso: str, *,
                       kind: str | None = None, series: str | None = None, include_all: bool = False) -> int:
    """Drafts created at or after since_iso (UTC, _now() format); rejected and failed ones are
    ignored unless include_all."""
    sql = "SELECT COUNT(*) FROM drafts WHERE created_at >= ?"
    if not include_all:
        sql += " AND status NOT IN ('rejected','failed')"
    args: list[Any] = [since_iso]
    if kind is not None:
        sql += " AND kind = ?"
        args.append(kind)
    if series is not None:
        sql += " AND series = ?"
        args.append(series)
    return int(conn.execute(sql, args).fetchone()[0])


def drafts_to_cleanup(conn: sqlite3.Connection, days: int) -> list[sqlite3.Row]:
    """Finished drafts (published/rejected/failed/partial) not updated within `days` days,
    plus abandoned in-flight ones (rendered/awaiting_voice/publishing) older than 2*days."""
    def fmt(d):
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - d * 86400))
    return conn.execute(
        "SELECT * FROM drafts WHERE "
        "(status IN ('published','rejected','failed','partial') AND updated_at < ?) OR "
        "(status IN ('rendered','awaiting_voice','publishing') AND updated_at < ?)",
        (fmt(days), fmt(2 * days)),
    ).fetchall()


def seconds_since(ts: str | None) -> float | None:
    """Seconds since a UTC timestamp written by _now(); None if unparsable."""
    try:
        return time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def latest_awaiting_voice(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM drafts WHERE status='awaiting_voice' ORDER BY id DESC LIMIT 1"
    ).fetchone()


# --- kv ----------------------------------------------------------------------

def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


# --- KEV ---------------------------------------------------------------------

def kev_seen_ids(conn: sqlite3.Connection) -> set[str]:
    return {r["cve_id"] for r in conn.execute("SELECT cve_id FROM kev_seen").fetchall()}


def mark_kev_seen(conn: sqlite3.Connection, entries: Iterable[tuple[str, str]]) -> None:
    """entries: (cve_id, date_added). Already-seen CVEs keep their original seen_at."""
    now = _now()
    conn.executemany(
        "INSERT OR IGNORE INTO kev_seen(cve_id,date_added,seen_at) VALUES(?,?,?)",
        [(cve, date, now) for cve, date in entries],
    )
    conn.commit()


# --- RSS urgency -------------------------------------------------------------

def get_urgency(conn: sqlite3.Connection, url: str) -> int | None:
    row = conn.execute("SELECT score FROM urgency WHERE url=?", (url,)).fetchone()
    return int(row["score"]) if row else None


def set_urgency(conn: sqlite3.Connection, url: str, score: int) -> None:
    conn.execute(
        "INSERT INTO urgency(url,score,scored_at) VALUES(?,?,?)"
        " ON CONFLICT(url) DO UPDATE SET score=excluded.score, scored_at=excluded.scored_at",
        (url, int(score), _now()),
    )
    conn.commit()


# --- consumer relevance cache -------------------------------------------------

def get_relevance(conn: sqlite3.Connection, url: str, version: str) -> dict | None:
    """Cached relevance for url, only when it was scored with the same prompt version."""
    row = conn.execute("SELECT score, who, big, version FROM relevance WHERE url=?", (url,)).fetchone()
    if not row or row["version"] != version:
        return None
    return {"score": None if row["score"] is None else int(row["score"]),
            "who": row["who"] or "", "big": bool(row["big"]), "version": row["version"]}


def set_relevance(conn: sqlite3.Connection, url: str, score: int, who: str, big: bool, version: str) -> None:
    conn.execute(
        "INSERT INTO relevance(url,score,who,big,version,scored_at) VALUES(?,?,?,?,?,?)"
        " ON CONFLICT(url) DO UPDATE SET score=excluded.score, who=excluded.who, big=excluded.big,"
        " version=excluded.version, scored_at=excluded.scored_at",
        (url, int(score), who or "", 1 if big else 0, version, _now()),
    )
    conn.commit()


# --- episode numbering -------------------------------------------------------

def _live_where(series: str | None, exclude_breaking: bool, stale_hours) -> tuple[str, list]:
    """SQL condition + params for drafts that hold an episode slot in `series`.

    Live = same series, not a recap, not rejected, not failed (a failed draft that already rendered
    a video keeps its number so a retry or re-render cannot reuse it), optionally not a breaking
    draft, and not stale (rendered/awaiting_voice, never uploaded, untouched for `stale_hours`)."""
    sql = (f" series IS ? AND {news_kind_sql()} AND status != 'rejected'"
           " AND (status != 'failed' OR COALESCE(video_path,'') != '')")
    args: list = [series]
    if exclude_breaking:
        sql += " AND COALESCE(kind,'regular') != 'breaking'"
    if stale_hours is not None and float(stale_hours) > 0:
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - float(stale_hours) * 3600))
        sql += (" AND NOT (status IN ('rendered','awaiting_voice') AND youtube_id IS NULL"
                " AND tiktok_publish_id IS NULL AND updated_at < ?)")
        args.append(cutoff)
    return sql, args


def next_episode(conn: sqlite3.Connection, draft_id: int, series: str | None, *,
                 exclude_breaking: bool = False, stale_hours=None) -> int:
    """The number `draft_id` takes in `series` now (no writes); shared by assign_episode and the
    publish-time peek so both always agree.

    n = max(highest earlier episode, count of earlier live drafts) + 1, skipping any number another
    live draft of the series already holds."""
    live, args = _live_where(series, exclude_breaking, stale_hours)
    row = conn.execute(f"SELECT MAX(episode), COUNT(*) FROM drafts WHERE {live} AND id < ?",
                       (*args, draft_id)).fetchone()
    top, earlier = int(row[0] or 0), int(row[1] or 0)
    # every earlier live draft (numbered or not yet) gets a slot before this one; never go
    # below an already-used number (a rejection must not hand a published number out again)
    n = max(top, earlier) + 1
    taken = {int(r[0]) for r in conn.execute(
        f"SELECT episode FROM drafts WHERE {live} AND id != ? AND episode IS NOT NULL",
        (*args, draft_id))}
    while n in taken:
        n += 1
    return n


def publish_episode(conn: sqlite3.Connection, draft_id: int, series: str | None, *,
                    exclude_breaking: bool = False) -> int:
    """The number `draft_id` must carry when it goes out now: one past what is actually out in
    `series` (published, partial or publishing; never rejected, failed or still pending drafts),
    so a rejected or skipped draft never leaves a gap in the public numbering.

    n = max(highest published episode, count of published drafts) + 1."""
    sql = (f" series IS ? AND {news_kind_sql()} AND status IN ('published','partial','publishing')")
    args: list = [series]
    if exclude_breaking:
        sql += " AND COALESCE(kind,'regular') != 'breaking'"
    row = conn.execute(f"SELECT MAX(episode), COUNT(*) FROM drafts WHERE {sql} AND id != ?",
                       (*args, draft_id)).fetchone()
    return max(int(row[0] or 0), int(row[1] or 0)) + 1


def assign_episode(conn: sqlite3.Connection, draft_id: int, series: str | None, *,
                   exclude_breaking: bool = False, stale_hours=None) -> int:
    """Atomically number a draft within its series and store it in drafts.episode (see next_episode
    for the rule). Runs in BEGIN IMMEDIATE so concurrent renders serialise on the write lock."""
    conn.commit()  # no transaction may be open when BEGIN IMMEDIATE runs
    conn.execute("BEGIN IMMEDIATE")
    try:
        n = next_episode(conn, draft_id, series, exclude_breaking=exclude_breaking,
                         stale_hours=stale_hours)
        conn.execute("UPDATE drafts SET episode=?, updated_at=? WHERE id=?", (n, _now(), draft_id))
        conn.commit()
        return n
    except BaseException:
        conn.rollback()
        raise


# --- CVE de-duplication ------------------------------------------------------

def cve_used(conn: sqlite3.Connection, cve_id: str, since: str | None = None) -> bool:
    """True if the CVE was used; with `since` (UTC '%Y-%m-%dT%H:%M:%S', as stored in used_at) only newer rows count."""
    if since:
        return conn.execute("SELECT 1 FROM cve_used WHERE cve_id=? AND used_at>=?", (cve_id, since)).fetchone() is not None
    return conn.execute("SELECT 1 FROM cve_used WHERE cve_id=?", (cve_id,)).fetchone() is not None


def mark_cve_used(conn: sqlite3.Connection, cve_id: str, draft_id: int | None) -> None:
    conn.execute(
        "INSERT INTO cve_used(cve_id,draft_id,used_at) VALUES(?,?,?)"
        " ON CONFLICT(cve_id) DO UPDATE SET draft_id=excluded.draft_id, used_at=excluded.used_at",
        (cve_id, draft_id, _now()),
    )
    conn.commit()


# --- analytics ---------------------------------------------------------------

def published_videos(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    """Published drafts with a YouTube ID, last updated at or after since_iso."""
    return conn.execute(
        "SELECT * FROM drafts WHERE status='published' AND youtube_id IS NOT NULL"
        " AND updated_at >= ? ORDER BY id",
        (since_iso,),
    ).fetchall()


def upsert_video_stats(conn: sqlite3.Connection, youtube_id: str, *, draft_id: int | None = None,
                       views: int = 0, likes: int = 0, comments: int = 0,
                       avg_view_pct: float | None = None, avg_view_sec: float | None = None) -> None:
    """Store one video's stats. A None draft_id or average keeps the value already stored,
    so a fetch without the analytics scope does not erase earlier averages."""
    conn.execute(
        """INSERT INTO video_stats(youtube_id,draft_id,views,likes,comments,avg_view_pct,avg_view_sec,fetched_at)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(youtube_id) DO UPDATE SET
             draft_id=COALESCE(excluded.draft_id, video_stats.draft_id),
             views=excluded.views, likes=excluded.likes, comments=excluded.comments,
             avg_view_pct=COALESCE(excluded.avg_view_pct, video_stats.avg_view_pct),
             avg_view_sec=COALESCE(excluded.avg_view_sec, video_stats.avg_view_sec),
             fetched_at=excluded.fetched_at""",
        (youtube_id, draft_id, int(views), int(likes), int(comments), avg_view_pct, avg_view_sec, _now()),
    )
    conn.commit()


def all_video_stats(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM video_stats ORDER BY youtube_id").fetchall()


# --- weekly recap ------------------------------------------------------------

def recap_candidates(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    """Published Shorts (not recaps) with a YouTube ID, last updated at or after since_iso, newest first.
    Each row also carries the source story's summary, title and source (None when the story row is missing)."""
    return conn.execute(
        "SELECT d.*, s.summary AS story_summary, s.title AS story_title, s.source AS story_source"
        " FROM drafts d LEFT JOIN stories s ON s.url = d.story_url"
        f" WHERE {news_kind_sql('d')} AND d.youtube_id IS NOT NULL"
        " AND d.status IN ('published','partial') AND d.updated_at >= ?"
        " ORDER BY d.updated_at DESC",
        (since_iso,),
    ).fetchall()


def find_recap(conn: sqlite3.Connection, week: str) -> sqlite3.Row | None:
    """Newest recap draft for an ISO week key such as '2026-W47' (story_url 'recap:<week>')."""
    return conn.execute(
        "SELECT * FROM drafts WHERE kind='recap' AND story_url='recap:' || ?"
        " ORDER BY id DESC LIMIT 1",
        (week,),
    ).fetchone()


def count_published_recaps(conn: sqlite3.Connection) -> int:
    """Recaps that reached YouTube or TikTok (status published or partial)."""
    row = conn.execute(
        "SELECT COUNT(*) FROM drafts WHERE kind='recap' AND status IN ('published','partial')").fetchone()
    return int(row[0] or 0)


def views_for(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, int]:
    """Stored view counts keyed by YouTube ID. IDs with no video_stats row are omitted."""
    ids = list({str(i) for i in ids if i})
    out: dict[str, int] = {}
    for start in range(0, len(ids), 500):  # stay well under SQLite's bound-parameter limit
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(
            f"SELECT youtube_id, views FROM video_stats WHERE youtube_id IN ({marks})", chunk
        ).fetchall():
            out[r["youtube_id"]] = int(r["views"] or 0)
    return out


# --- lab files (Nextcloud lab recordings) ------------------------------------

# Columns a lab_files row may be inserted or updated with. id is the key; updated_at is set here.
LAB_FILE_FIELDS = {
    "path", "fileid", "etag", "size", "mtime", "stable_polls", "changed_at", "status", "draft_id",
    "processed_etag", "changed_notified", "attempts", "error", "first_seen", "last_seen", "processed_at",
}


def lab_file_get(conn: sqlite3.Connection, file_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM lab_files WHERE id=?", (file_id,)).fetchone()


def lab_file_by_path(conn: sqlite3.Connection, path: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM lab_files WHERE path=?", (path,)).fetchone()


def lab_files(conn: sqlite3.Connection, statuses: Iterable[str] | None = None) -> list[sqlite3.Row]:
    """Lab files oldest first, optionally only those with one of the given statuses."""
    if statuses is None:
        return conn.execute("SELECT * FROM lab_files ORDER BY first_seen, id").fetchall()
    wanted = list(statuses)
    if not wanted:
        return []
    marks = ",".join("?" * len(wanted))
    return conn.execute(
        f"SELECT * FROM lab_files WHERE status IN ({marks}) ORDER BY first_seen, id", wanted
    ).fetchall()


def lab_file_insert(conn: sqlite3.Connection, **fields: Any) -> int:
    """Insert a lab_files row. Fields must be LAB_FILE_FIELDS plus the required path."""
    if "path" not in fields:
        raise ValueError("lab_file_insert requires path")
    bad = set(fields) - LAB_FILE_FIELDS
    if bad:
        raise ValueError(f"Unknown lab file fields: {sorted(bad)}")
    cols = list(fields) + ["updated_at"]
    vals = list(fields.values()) + [_now()]
    cur = conn.execute(
        f"INSERT INTO lab_files({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
    conn.commit()
    return int(cur.lastrowid)


def lab_file_update(conn: sqlite3.Connection, file_id: int, **fields: Any) -> None:
    """Update a lab_files row; only LAB_FILE_FIELDS minus path may change. Sets updated_at."""
    if not fields:
        return
    bad = set(fields) - (LAB_FILE_FIELDS - {"path"})
    if bad:
        raise ValueError(f"Unknown lab file fields: {sorted(bad)}")
    if fields.get("status") in ("done", "rejected", "failed") and "processed_at" not in fields:
        fields = {**fields, "processed_at": _now()}   # when a file reached a final state (polls never touch it)
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE lab_files SET {sets}, updated_at=? WHERE id=?",
                 (*fields.values(), _now(), file_id))
    conn.commit()
