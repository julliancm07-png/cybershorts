"""Growth helpers: numbered series, episode labels, titles/descriptions/captions with the channel promise.

Everything here is derived from fields written into a draft's data at creation time (youtube_title_base,
description_base, promise, series) plus config switches re-checked at render. Drafts without
`youtube_title_base` (made before this feature) are never touched.
"""
from __future__ import annotations

import re

from . import db
from .config import Config

MAX_TITLE_UNITS = 100
SHORTS_TAG = " #Shorts"
MIN_BODY_UNITS = 25  # shortest title body worth keeping next to an episode label


def units(text: str) -> int:
    """Length in UTF-16 code units (what YouTube counts; an emoji is usually 2)."""
    return len(text.encode("utf-16-le")) // 2


def _fmt(template: str, fallback: str, **kw) -> str:
    try:
        return str(template).format(**kw)
    except (KeyError, IndexError, ValueError):
        return fallback.format(**kw)


def series_item(cfg: Config, name) -> dict | None:
    """The configured series (items first, then the default) named `name`, case-insensitive."""
    want = str(name or "").strip().lower()
    if not want:
        return None
    for item in cfg.get("series.items", None) or []:
        if isinstance(item, dict) and str(item.get("name", "")).strip().lower() == want:
            return dict(item)
    d = cfg.get("series.default", None)
    if isinstance(d, dict) and str(d.get("name", "")).strip().lower() == want:
        return dict(d)
    return None


def default_series(cfg: Config, breaking: bool = False) -> dict | None:
    """The catch-all series for stories that match no other one, or None (off, or breaking and
    series.default.breaking is false)."""
    if not cfg.get("series.enabled", True):
        return None
    d = cfg.get("series.default", None)
    if not isinstance(d, dict) or not d.get("enabled", True) or not str(d.get("name", "")).strip():
        return None
    if breaking and not d.get("breaking", False):
        return None
    return dict(d)


def numbered_allowed(cfg: Config, data: dict) -> bool:
    """Whether this draft gets an episode number: episodes on, a series, and (for breaking drafts)
    series.default.breaking."""
    if not (cfg.get("series.enabled", True) and cfg.get("series.episodes", True)):
        return False
    if not str(data.get("series") or "").strip():
        return False
    if data.get("breaking") and not bool((cfg.get("series.default", None) or {}).get("breaking", False)):
        return False
    return True


def badge_text(cfg: Config, item: dict | None, n) -> str:
    base = str((item or {}).get("badge") or "").strip()
    if not base:
        return ""
    return _fmt(cfg.get("series.badge_format", "{badge} #{n}"), "{badge} #{n}", badge=base, n=n).strip()


def episode_label(cfg: Config, series: str, n) -> str:
    return _fmt(cfg.get("series.caption_format", "{series} #{n}"), "{series} #{n}",
                series=series, n=n).strip()


def _clip_units(text: str, limit: int) -> str:
    out, used = [], 0
    for ch in text:
        u = units(ch)
        if used + u > limit:
            break
        out.append(ch)
        used += u
    return "".join(out)


def _truncate_units(body: str, limit: int) -> str:
    if units(body) <= limit:
        return body
    return _clip_units(body, max(0, limit - 1)).rstrip() + "…"


def fit_title(cfg: Config, base: str, series: str | None = None, n=None) -> str:
    """`title_format` applied to the base title, ending in ' #Shorts', at most 100 UTF-16 units.
    The body is truncated with an ellipsis if needed; the series label is dropped when too little
    of the body would be left."""
    body = re.sub(r"(\s*#Shorts)+\s*$", "", str(base or ""), flags=re.I).strip()
    room_plain = MAX_TITLE_UNITS - units(SHORTS_TAG)
    if series and n is not None:
        fmt = str(cfg.get("series.title_format", "{title} | {series} #{n}"))
        if "{title}" in fmt:
            pre, post = fmt.split("{title}", 1)
            pre = _fmt(pre, pre, series=series, n=n) if "{" in pre else pre
            post = _fmt(post, post, series=series, n=n) if "{" in post else post
            budget = room_plain - units(pre) - units(post)
            if budget >= MIN_BODY_UNITS or (budget > 0 and units(body) <= budget):
                return pre + _truncate_units(body, budget) + post + SHORTS_TAG
    return _truncate_units(body, room_plain) + SHORTS_TAG


def _promise(cfg: Config, data: dict | None = None) -> str:
    """The channel promise for metadata: the one stored in the draft, if the switches allow it."""
    if not (cfg.get("channel.promise_in_metadata", True) and str(cfg.get("channel.promise", "") or "").strip()):
        return ""
    return " ".join(str((data or {}).get("promise") or "").split())


def compose_description(base: str, label: str | None = None, promise: str = "") -> str:
    head = "\n".join(x for x in (promise.strip(), (label or "").strip()) if x)
    return f"{head}\n\n{base}".strip() if head else base


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s+", str(text or "").strip().split("\n")[0], maxsplit=1)[0]


def compose_tiktok_caption(cfg: Config, data: dict) -> str:
    tags = " ".join(f"#{t}" for t in data.get("hashtags", []))
    first = _first_sentence(data.get("description_base") or data.get("description") or "")
    label = str(data.get("episode_label") or "").strip()
    parts = [_promise(cfg, data), f"{label}: {first}" if label else first, tags]
    return " ".join(p for p in parts if p).strip()


def numbering_opts(cfg: Config) -> dict:
    """db.next_episode options from config: breaking drafts only count when they are numbered, and
    unactioned drafts go stale after series.stale_hours."""
    return {"exclude_breaking": not bool((cfg.get("series.default", None) or {}).get("breaking", False)),
            "stale_hours": cfg.get("series.stale_hours", 48)}


def peek_episode(conn, draft_id: int, series: str | None, cfg: Config | None = None) -> int:
    """What db.assign_episode would hand out now, without writing."""
    return db.next_episode(conn, draft_id, series, **(numbering_opts(cfg) if cfg is not None else {}))


def publish_episode(conn, draft_id: int, series: str | None, cfg: Config) -> int:
    """The number the draft must carry when published now (see db.publish_episode)."""
    return db.publish_episode(conn, draft_id, series,
                              exclude_breaking=numbering_opts(cfg)["exclude_breaking"])


def apply_episode(cfg: Config, conn, draft_id: int, data: dict, episode: int | None = None) -> dict:
    """Number the draft within its series (when allowed) and recompose its title, description and
    TikTok caption from the stored base fields. Returns a new dict; `data` is returned unchanged
    for drafts that carry no `youtube_title_base`. `episode` forces that number (renumbering at
    publish) instead of assigning the next free one."""
    if "youtube_title_base" not in data:
        return data
    out = dict(data)
    series = str(out.get("series") or "").strip()
    n = None
    if numbered_allowed(cfg, out):
        if episode is not None:
            n = int(episode)
            conn.execute("UPDATE drafts SET episode=?, updated_at=? WHERE id=?", (n, db._now(), draft_id))
            conn.commit()
        else:
            n = db.assign_episode(conn, draft_id, series, **numbering_opts(cfg))
    if n is None:  # not numbered (or switched off since an earlier render): free the number
        conn.execute("UPDATE drafts SET episode=NULL WHERE id=? AND episode IS NOT NULL", (draft_id,))
        conn.commit()
    label = episode_label(cfg, series, n) if n is not None else ""
    if n is not None:
        out["episode"], out["episode_label"] = n, label
    else:
        out.pop("episode", None)
        out.pop("episode_label", None)
    out["youtube_title"] = fit_title(cfg, out["youtube_title_base"], series if n is not None else None, n)
    if "description_base" in out:
        out["description"] = compose_description(out["description_base"], label, _promise(cfg, out))
    out["tiktok_caption"] = compose_tiktok_caption(cfg, out)
    return out
