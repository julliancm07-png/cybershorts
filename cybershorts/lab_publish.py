"""Lab walkthrough review message and YouTube-only publish (never TikTok).

Contract with lab.py. The draft row is kind='lab' (status 'rendered', video_path = videos/draft_{id}.mp4)
and its data_json holds:
  title            str   YouTube title (<=100)
  description      str   full YouTube description (summary, steps, chapters, safety line, hashtags)
  tags             list  YouTube tags (<=15)
  first_comment    str   comment text, may be empty
  chapters         list  [{"start_seconds": int, "title": str}] or [[seconds, title]], final (intro-shifted) times
  thumbnail_text   str   text on the thumbnail
  warnings         list  human lines, each starting with the warning sign (metadata, facts, codec ...)
  flags            list  safety scan hits [{"t": seconds, "kind": str, "text": redacted}]
  duration         float final video length in seconds (incl. intro/outro)
  edited_duration  float length of the edited recording in seconds
  cut_seconds      float seconds of silence removed
  source_note      str   source-codec warning for the review message, may be empty
Files: videos/draft_{id}.mp4, work/draft_{id}_thumb.jpg, work/draft_{id}_preview.mp4, work/draft_{id}.srt.
"""
from __future__ import annotations

import html
import logging
from pathlib import Path

from . import db, lab_safety, pipeline, recap_publish

log = logging.getLogger("cybershorts")

CAPTION_LIMIT = 1024
VERIFY_HINT = recap_publish.VERIFY_HINT
SCOPE_NOTE = "Captions skipped: token lacks the youtube.force-ssl scope; re-run auth_youtube.py"


def _esc(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=False)


def _chapter_lines(data: dict) -> list[str]:
    out = []
    for ch in data.get("chapters") or []:
        try:
            if isinstance(ch, dict):
                sec, title = ch["start_seconds"], ch["title"]
            else:
                sec, title = ch[0], ch[1]
            out.append(f"{recap_publish._fmt_time(sec)} {' '.join(str(title).split())}")
        except (TypeError, ValueError, IndexError, KeyError):
            continue
    return out


def _all_flag_lines(data: dict) -> list[str]:
    lines = []
    for w in data.get("warnings") or []:
        w = " ".join(str(w).split())
        if w:
            lines.append(w if w.startswith("⚠") else f"⚠️ {w}")
    lines.extend(lab_safety.flag_lines(data.get("flags") or [], limit=10 ** 6))
    return lines


def _build(data: dict, draft_id: int) -> tuple[str, int, int]:
    """(caption, flag lines shown, flag lines total). Trims chapters first, then flags, then the title;
    the scrub reminder is never cut."""
    title = " ".join(str(data.get("title") or "").split())
    chapters = _chapter_lines(data)
    flags = _all_flag_lines(data)
    meta = []
    try:
        ed = data.get("edited_duration")
        if ed:
            meta.append(recap_publish._fmt_time(ed))
        cut = float(data.get("cut_seconds") or 0)
        if cut >= 1:
            meta.append(f"cut {recap_publish._fmt_time(cut)}")
    except (TypeError, ValueError):
        pass
    note = " ".join(str(data.get("source_note") or "").split())
    thumb = " ".join(str(data.get("thumbnail_text") or "").split())

    def build(max_ch: int, max_fl: int, title_len: int, extras: bool = True) -> tuple[str, int]:
        t = title if len(title) <= title_len else title[: title_len - 1].rstrip() + "…"
        blocks = [f"🧪 Lab walkthrough #{draft_id}", f"<b>{_esc(t)}</b>"]
        if meta and extras:
            blocks.append(_esc(" · ".join(meta)))
        if note and extras:
            blocks.append(_esc(note))
        if chapters and max_ch > 0:
            shown = chapters[:max_ch]
            if len(shown) < len(chapters):
                shown = shown + [f"… +{len(chapters) - len(shown)} more"]
            blocks.append("\n".join(_esc(c) for c in shown))
        elif not chapters:
            blocks.append("⚠️ No chapters")
        n = min(max_fl, len(flags))
        if n:
            shown_f = flags[:n]
            if n < len(flags):
                shown_f = shown_f + [f"+{len(flags) - n} more"]
            blocks.append("\n".join(_esc(x) for x in shown_f))
        blocks.append("🔎 " + _esc(lab_safety.SCRUB_REMINDER))
        if thumb and extras:
            blocks.append(f"🖼 {_esc(thumb)}")
        return "\n\n".join(b for b in blocks if b), n

    max_ch, max_fl, title_len, extras = len(chapters), 6, 100, True
    cap, n = build(max_ch, max_fl, title_len)
    while len(cap) > CAPTION_LIMIT and max_ch > 0:
        max_ch -= 1
        cap, n = build(max_ch, max_fl, title_len)
    while len(cap) > CAPTION_LIMIT and max_fl > 0:
        max_fl -= 1
        cap, n = build(max_ch, max_fl, title_len)
    while len(cap) > CAPTION_LIMIT and title_len > 20:
        title_len -= 20
        cap, n = build(max_ch, max_fl, title_len)
    if len(cap) > CAPTION_LIMIT:
        extras = False
        cap, n = build(max_ch, max_fl, title_len, extras)
    if len(cap) > CAPTION_LIMIT:  # only escaping blow-up left: shrink the title, never the reminder
        while len(cap) > CAPTION_LIMIT and title_len > 1:
            title_len = max(1, title_len - 10)
            cap, n = build(max_ch, max_fl, title_len, extras)
    return cap, n, len(flags)


def lab_caption(data: dict, draft_id: int) -> str:
    """HTML Telegram caption, every dynamic value escaped, <= 1024 chars."""
    return _build(data, draft_id)[0]


def _flag_followup(data: dict, draft_id: int) -> str:
    lines = _all_flag_lines(data)
    text = f"Lab walkthrough #{draft_id}: all {len(lines)} flags\n" + "\n".join(lines)
    return _esc(text)[:4096]


def send_review(cfg, draft_id: int, data: dict, preview, thumb, full) -> int | None:
    """Review message via the recap one (YouTube-only keyboard); full flag list follows when the caption cut some."""
    cap, shown, total = _build(data, draft_id)
    mid = recap_publish.send_review(cfg, draft_id, data, preview, thumb, full, caption=cap)
    if shown < total:
        try:
            pipeline._telegram(cfg).send_message(_flag_followup(data, draft_id))
        except Exception as e:  # noqa: BLE001
            log.warning("Lab flag follow-up send failed: %s", type(e).__name__)
    return mid


def _caption_step(cfg, draft_id: int, vid: str, row) -> str:
    from . import youtube

    if not cfg.get("lab.captions", True):
        return ""
    if (row["yt_caption_id"] or ""):
        return ""
    srt = Path(cfg.path("work", f"draft_{draft_id}.srt"))
    if not srt.exists():
        return "Captions skipped: no SRT file"
    if not youtube.has_scope(cfg, youtube.SCOPE_FORCE_SSL):
        return SCOPE_NOTE
    name = str(cfg.get("lab.caption_name", "English"))
    cid = youtube.find_caption(cfg, vid, name)
    if cid:
        pipeline._save_fields(cfg, draft_id, yt_caption_id=cid)
        return "💬 Captions already on YouTube"
    cid, reason = youtube.upload_caption(cfg, vid, srt, language=str(cfg.get("lab.language", "en")), name=name)
    if not cid:
        return f"⚠️ Captions not uploaded: {reason}"
    pipeline._save_fields(cfg, draft_id, yt_caption_id=cid)
    return "💬 Captions uploaded"


def _comment_step(cfg, draft_id: int, vid: str, data: dict, row) -> str:
    text = str(data.get("first_comment") or "").strip()
    if not cfg.get("lab.first_comment", True) or not text or (row["yt_comment_id"] or ""):
        return ""
    from . import youtube

    cid, reason = youtube.post_comment(cfg, vid, text)
    if not cid:
        return f"Comment skipped: {reason}"
    try:
        pipeline._save_fields(cfg, draft_id, yt_comment_id=cid)
    except Exception as e:  # noqa: BLE001
        log.warning("Could not store comment id: %s", type(e).__name__)
    return "💬 First comment posted. Pin it in the YouTube app (the API can't pin comments)."


def publish(cfg, draft_id: int) -> str:
    """Upload a lab walkthrough to YouTube (never TikTok). Re-running only does the missing steps."""
    conn = db.connect(cfg)
    try:
        row = db.get_draft(conn, draft_id)
        if row is None:
            raise ValueError(f"Draft {draft_id} not found")
        if not cfg.get("youtube.enabled", True):
            return f"Lab {draft_id}: YouTube is turned off (youtube.enabled: false); nothing was uploaded."
        if row["status"] == "publishing":
            age = db.seconds_since(row["updated_at"])
            if age is None or age <= pipeline.STUCK_PUBLISHING_SECONDS:
                return f"Draft {draft_id} is already publishing."
            log.warning("Lab %s stuck in publishing for %.0fs; retrying", draft_id, age)
        if not row["youtube_id"] and (not row["video_path"] or not Path(row["video_path"]).exists()):
            raise RuntimeError(f"Draft {draft_id} has no rendered video")
        data = pipeline._draft_data(row)
        db.update_draft(conn, draft_id, status="publishing")
    finally:
        conn.close()

    lines: list[str] = []
    vid = row["youtube_id"]
    error = None
    if vid:
        lines.append(f"YouTube: already uploaded https://youtu.be/{vid}")
    else:
        try:
            from . import youtube

            vid = youtube.upload(cfg, Path(row["video_path"]), data.get("title", ""), data.get("description", ""),
                                 data.get("tags", []), category_id=str(cfg.get("lab.category_id", "28")),
                                 privacy=cfg.get("lab.privacy", "public"), synthetic=False,
                                 language=str(cfg.get("lab.language", "en")))
            pipeline._save_fields(cfg, draft_id, youtube_id=vid)
            lines.append(f"YouTube: https://youtu.be/{vid}")
        except Exception as e:  # noqa: BLE001
            log.error("Lab YouTube upload failed: %s", e)
            error = f"YouTube: {pipeline._short_error(cfg, e)}"
            lines.append(f"YouTube failed: {pipeline._short_error(cfg, e)}")
            vid = None
    if vid:
        thumb = Path(cfg.path("work", f"draft_{draft_id}_thumb.jpg"))
        ok, reason = False, "no thumbnail file"
        try:
            from . import youtube

            if thumb.exists():
                ok, reason = youtube.set_thumbnail(cfg, vid, thumb)
        except Exception as e:  # noqa: BLE001
            ok, reason = False, pipeline._short_error(cfg, e, 100)
        if ok:
            lines.append("🖼 Thumbnail set")
        else:
            low = str(reason).lower()
            hint = f". {VERIFY_HINT}" if ("403" in low or "not allowed" in low) else ""
            lines.append(f"⚠️ Thumbnail not set: {reason}{hint}")
        conn = db.connect(cfg)
        try:
            row = db.get_draft(conn, draft_id) or row
        finally:
            conn.close()
        for step in (lambda: _caption_step(cfg, draft_id, vid, row),
                     lambda: _comment_step(cfg, draft_id, vid, data, row)):
            try:
                note = step()
            except Exception as e:  # noqa: BLE001
                note = f"Step skipped: {pipeline._short_error(cfg, e, 100)}"
            if note:
                lines.append(note)
    status = "published" if vid else "failed"
    conn = db.connect(cfg)
    try:
        db.update_draft(conn, draft_id, status=status, error=error[:1000] if error else None)
    finally:
        conn.close()
    return f"Lab {draft_id}: {status}\n" + "\n".join(lines)
