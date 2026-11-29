"""Weekly YouTube performance pull, learnings for the writer, and a Telegram report."""
from __future__ import annotations

import html
import json
import logging
import re
import time
from pathlib import Path

from . import db, writer, youtube

log = logging.getLogger("cybershorts")

HEADER = "# Learnings from past videos (style guidance, not facts)\n"
_URL_RE = re.compile(r"https?://\S+")


def learnings_path(cfg) -> Path:
    return Path(cfg.path("learnings.md"))


def read_learnings(cfg) -> str:
    """Learnings text, capped to analytics.learnings_max_chars. Empty on any problem."""
    try:
        text = learnings_path(cfg).read_text(encoding="utf-8")
    except OSError:
        return ""
    return cap_text(text, int(cfg.get("analytics.learnings_max_chars", 800) or 800))


def cap_text(text: str, limit: int) -> str:
    """Trim to `limit` chars, cutting at a line boundary where possible."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if "\n" in cut:
        cut = cut[: cut.rindex("\n")]
    return cut.rstrip()


def _iso(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - seconds_ago))


def _send(cfg, text: str) -> None:
    if not (cfg.telegram_bot_token and cfg.telegram_chat_id):
        return
    try:
        from .telegram import Telegram

        Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id).send_message(text)
    except Exception as e:  # noqa: BLE001
        log.warning("Analytics Telegram message failed: %s", type(e).__name__)


def _row(r) -> dict:
    try:
        return dict(r)
    except (TypeError, ValueError):
        return {}


def _describe(v: dict) -> dict:
    try:
        data = json.loads(v.get("data_json") or "{}")
    except ValueError:
        data = {}
    script = str(data.get("script") or "")
    first = script.strip().split("\n\n")[0].strip() if script.strip() else ""
    def _int(x):
        try:
            return int(x) if x is not None and x != "" else None
        except (TypeError, ValueError):
            return None

    consumer = _int(v.get("consumer_score"))
    if consumer is None:
        consumer = _int(data.get("consumer_score"))
    episode = _int(v.get("episode"))
    if episode is None:
        episode = _int(data.get("episode"))
    return {
        "consumer_score": consumer,
        "episode": episode,
        "title": str(data.get("youtube_title") or data.get("on_screen_title") or "")[:100],
        "hook": first[:160],
        "series": v.get("series") or "",
        "kind": v.get("kind") or "regular",
        "words": len(script.split()),
    }


def _na(x):
    return "?" if x is None else x


def build_prompt(top: list[dict], bottom: list[dict]) -> list[dict]:
    def fmt(rows):
        return "\n".join(
            "- views=%s retention=%s%% | title: %s | hook: %s | series: %s | kind: %s | words: %s"
            " | consumer=%s | ep=%s | subs=%s" % (
                r["views"], r.get("pct", "?"), r["title"], r["hook"], r["series"] or "none", r["kind"], r["words"],
                _na(r.get("consumer_score")), _na(r.get("episode")), _na(r.get("subs")))
            for r in rows)
    system = ("You analyse short-form video performance for a cybersecurity news channel. Compare the best "
              "and worst videos and infer what writing patterns (hook style, length, topic, series) seem to "
              "help. Reply with at most 6 bullet points, one per line starting with '- ', each under 120 "
              "characters. Style guidance only: no facts about specific news stories, no URLs.")
    user = "BEST videos:\n%s\n\nWORST videos:\n%s" % (fmt(top), fmt(bottom))
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_bullets(text: str, max_items: int = 6, max_len: int = 120) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not re.match(r"^([-*•]|\d+[.)])\s+", line):
            continue
        line = re.sub(r"^([-*•]|\d+[.)])\s+", "", line)
        line = _URL_RE.sub("", line).strip()
        if line:
            out.append(line[:max_len].rstrip())
        if len(out) >= max_items:
            break
    return out


def write_learnings(cfg, bullets: list[str]) -> str:
    limit = int(cfg.get("analytics.learnings_max_chars", 800) or 800)
    body = cap_text(HEADER + "\n".join("- " + b for b in bullets), limit)
    p = learnings_path(cfg)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(body + "\n", encoding="utf-8")
    tmp.replace(p)
    return body


def build_report(cfg, vids: list[dict], learnings: str) -> str:
    """HTML (Telegram) weekly report. Every dynamic value is escaped."""
    e = lambda x: html.escape(str(x), quote=False)  # noqa: E731
    total_views = sum(v["views"] for v in vids)
    total_likes = sum(v["likes"] for v in vids)
    total_comments = sum(v["comments"] for v in vids)
    lines = ["<b>Weekly analytics</b>",
             "Videos tracked: %d | Views: %s | Likes: %s | Comments: %s" % (
                 len(vids), f"{total_views:,}", f"{total_likes:,}", f"{total_comments:,}"), ""]
    lines.append("<b>Top 3</b>")
    for v in sorted(vids, key=lambda x: x["views"], reverse=True)[:3]:
        pct = ("%.0f%% retained" % v["pct"]) if v.get("pct") else "retention n/a"
        lines.append("%s views | %s | %s" % (f"{v['views']:,}", e(pct), e(v["title"] or v["id"])))
    by_series: dict[str, list[dict]] = {}
    for v in vids:
        if v.get("series"):
            by_series.setdefault(v["series"], []).append(v)
    if by_series:
        lines += ["", "<b>By series</b>"]
        for name, vs in sorted(by_series.items(), key=lambda kv: -sum(x["views"] for x in kv[1]))[:6]:
            tv = sum(x["views"] for x in vs)
            ts = [x["subs"] for x in vs if x.get("subs") is not None]
            subs = ("%.1f subs/1k views" % (sum(ts) * 1000.0 / tv)) if ts and tv else "subs n/a"
            lines.append("%s (%d): avg %s views | %s" % (e(name[:40]), len(vs), f"{tv / len(vs):,.0f}", subs))
    scored = [v for v in vids if v.get("consumer_score") is not None]
    hi = [v for v in scored if v["consumer_score"] >= 7]
    lo = [v for v in scored if v["consumer_score"] < 7]
    if hi or lo:
        lines += ["", "<b>Consumer ≥7 vs &lt;7</b>"]
        for label, grp in (("≥7", hi), ("&lt;7", lo)):
            if not grp:
                continue
            pcts = [x["pct"] for x in grp if x.get("pct")]
            ret = ("%.0f%%" % (sum(pcts) / len(pcts))) if pcts else "n/a"
            lines.append("%s (%d): avg %s views | avg retention %s" % (
                label, len(grp), f"{sum(x['views'] for x in grp) / len(grp):,.0f}", ret))
    if learnings:
        lines += ["", "<b>Learnings</b>", e(learnings)]
    return "\n".join(lines)[:4000]


def run(cfg, telegram: bool = True) -> dict | None:
    """Pull stats, update learnings, send report. Never raises. Returns a summary dict or None."""
    try:
        return _run(cfg, telegram)
    except Exception as e:  # noqa: BLE001
        log.error("Analytics failed: %s: %s", type(e).__name__, str(e)[:150])
        return None


def _run(cfg, telegram: bool) -> dict | None:
    if not cfg.get("analytics.enabled", True):
        log.info("Analytics disabled")
        return None
    if not youtube.has_scope(cfg, youtube.SCOPE_FORCE_SSL):
        log.info("Analytics skipped: YouTube token lacks the force-ssl scope (re-run scripts/auth_youtube.py)")
        if telegram:
            _send(cfg, "Analytics skipped: YouTube token lacks the youtube.force-ssl scope. "
                       "Re-run scripts/auth_youtube.py and tick every box.")
        return None
    have_yta = youtube.has_scope(cfg, youtube.SCOPE_ANALYTICS)
    lookback = int(cfg.get("analytics.lookback_days", 90))
    min_age = float(cfg.get("analytics.min_age_hours", 48))
    conn = db.connect(cfg)
    try:
        db.init(conn)
        rows = [_row(r) for r in db.published_videos(conn, _iso(lookback * 86400))]
        rows = [r for r in rows if r.get("youtube_id")]
        aged = []
        for r in rows:
            age = db.seconds_since(r.get("updated_at") or r.get("created_at"))
            if age is None or age >= min_age * 3600:
                aged.append(r)
        if not aged:
            log.info("Analytics: no videos old enough yet")
            return {"videos": 0, "learnings": False}
        ids = [r["youtube_id"] for r in aged]
        stats = youtube.video_stats(cfg, ids)
        ana: dict = {}
        if have_yta:
            try:
                ana = youtube.analytics_stats(cfg, ids, time.strftime("%Y-%m-%d", time.gmtime(time.time() - lookback * 86400)))
            except Exception as e:  # noqa: BLE001
                log.warning("YouTube Analytics query failed: %s", type(e).__name__)
        else:
            log.info("Analytics: no yt-analytics scope; views/likes/comments only")
        vids = []
        for r in aged:
            st = stats.get(r["youtube_id"])
            if not st:
                continue
            a = ana.get(r["youtube_id"], {})
            db.upsert_video_stats(conn, r["youtube_id"], draft_id=r.get("id"), views=st["views"],
                                  likes=st["likes"], comments=st["comments"],
                                  avg_view_pct=a.get("avg_view_pct"), avg_view_sec=a.get("avg_view_sec"))
            d = _describe(r)
            d.update(id=r["youtube_id"], views=st["views"], likes=st["likes"], comments=st["comments"],
                     pct=a.get("avg_view_pct"), subs=a.get("subs_gained"))
            d["recap"] = (r.get("kind") or "regular") in db.NON_NEWS_KINDS
            vids.append(d)
    finally:
        conn.close()

    learned = False
    shorts = [v for v in vids if not v.get("recap")]  # recaps and lab videos must not skew Shorts learnings
    if len(shorts) >= int(cfg.get("analytics.min_videos", 6)):
        ranked = sorted(shorts, key=lambda v: (v["views"], v.get("pct") or 0), reverse=True)
        n = max(1, min(int(cfg.get("analytics.top_n", 5)), len(ranked) // 2))
        try:
            text = writer.chat(cfg, build_prompt(ranked[:n], ranked[-n:]), temperature=0.3,
                               model=cfg.get("analytics.model") or None)
            bullets = parse_bullets(text)
            if bullets:
                write_learnings(cfg, bullets)
                learned = True
        except Exception as e:  # noqa: BLE001
            log.warning("Learnings generation failed: %s", type(e).__name__)
    else:
        log.info("Analytics: %d videos, need %s for learnings", len(shorts), cfg.get("analytics.min_videos", 6))

    if telegram and cfg.get("analytics.report", True):
        _send(cfg, build_report(cfg, vids, read_learnings(cfg)))
    return {"videos": len(vids), "learnings": learned}
