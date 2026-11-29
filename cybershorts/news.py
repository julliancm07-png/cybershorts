"""Fetch RSS feeds into candidate stories."""
from __future__ import annotations

import calendar
import html
import json
import logging
import re
import sqlite3
import time
from typing import Any

import feedparser
import requests

from . import db, writer
from .config import Config

log = logging.getLogger("cybershorts")

UA = "Mozilla/5.0 (compatible; cybershorts/0.1; +https://github.com/)"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str, limit: int = 600) -> str:
    text = _TAG_RE.sub(" ", text or "")
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _entry_epoch(entry: Any) -> float | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            try:
                return float(calendar.timegm(t))
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def parse_feed(content: bytes | str, source: str) -> list[dict]:
    """Parse feed content into story dicts (no filtering)."""
    parsed = feedparser.parse(content)
    out: list[dict] = []
    for e in parsed.entries:
        url = (e.get("link") or "").strip()
        title = strip_html(e.get("title", ""), 300)
        if not url or not title:
            continue
        summary = strip_html(e.get("summary") or e.get("description") or "", 600)
        ts = _entry_epoch(e)
        published = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None
        out.append({"url": url, "title": title, "source": source, "published": published,
                    "summary": summary, "_ts": ts})
    return out


def fetch_candidates(cfg: Config, conn: sqlite3.Connection) -> list[dict]:
    max_age = float(cfg.get("news.max_age_hours", 36))
    max_n = int(cfg.get("news.max_candidates", 25))
    cutoff = time.time() - max_age * 3600
    items: dict[str, dict] = {}
    attempted = failed = 0
    for feed in cfg.get("feeds", []) or []:
        name, url = feed.get("name", "feed"), feed.get("url")
        if not url:
            continue
        attempted += 1
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
            r.raise_for_status()
            stories = parse_feed(r.content, name)
        except Exception as e:  # skip failing feed
            log.warning("Feed %s failed: %s", name, e)
            failed += 1
            continue
        for s in stories:
            if s["_ts"] is not None and s["_ts"] < cutoff:
                continue
            items.setdefault(s["url"], s)
    if attempted and failed == attempted:
        raise RuntimeError("All feeds failed")
    result: list[dict] = []
    for s in items.values():
        if db.story_used(conn, s["url"]):
            continue
        db.upsert_story(conn, s["url"], s["title"], s["source"], s["published"], s["summary"])
        result.append(s)
    result.sort(key=lambda s: s["_ts"] if s["_ts"] is not None else time.time(), reverse=True)
    for s in result:
        s.pop("_ts", None)
    return result[:max_n]


# -- consumer relevance ----------------------------------------------------------
RELEVANCE_VERSION = "1"

_RELEVANCE_SYSTEM = (
    "You rate cybersecurity headlines by how much a regular person (phone, email, bank, shopping, "
    "social media, home Wi-Fi) needs to know or do something about them, from 0 to 10. 9-10: act "
    "now (update the phone, browser or router, a public scam, a breach of a consumer service). "
    "3-6: some regular people are affected or should be aware. 0-2: enterprise or IT-only "
    "(servers, VPN gateways, developer tools), research, funding or business news. For each "
    "headline also give \"who\": who is affected, at most 5 words (for example \"Android users\"), "
    "and \"big\": true only if it is actively exploited AND very widely used, otherwise false. "
    "Reply with only a JSON array, one object per headline, in order, like "
    "[{\"score\":7,\"who\":\"Android users\",\"big\":false}]."
)


def _parse_relevance(text: str, n: int) -> list[dict | None]:
    """Tolerant parse into n entries of {score, who, big} (None where unusable). A bare
    array of numbers is accepted."""
    out: list[dict | None] = [None] * n
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return out
    try:
        arr = json.loads(m.group(0))
    except ValueError:
        return out
    if not isinstance(arr, list):
        return out
    for i, x in enumerate(arr[:n]):
        who, big = "", False
        if isinstance(x, dict):
            raw = x.get("score")
            who = " ".join(str(x.get("who") or "").split()[:5])
            big = x.get("big") is True or str(x.get("big")).lower() == "true"
        else:
            raw = x
        if isinstance(raw, bool):
            continue
        try:
            sc = max(0, min(10, int(round(float(raw)))))
        except (TypeError, ValueError, OverflowError):
            continue
        out[i] = {"score": sc, "who": who, "big": big}
    return out


def score_relevance(cfg, conn: sqlite3.Connection, items: list[dict]) -> None:
    """Set consumer_score (int|None), affects and big on each item. Cached per URL and prompt
    version; only uncached items go to the model, in one call. Failures cache nothing."""
    todo: list[dict] = []
    for it in items:
        cached = db.get_relevance(conn, it["url"], RELEVANCE_VERSION)
        if cached is not None:
            it["consumer_score"], it["affects"], it["big"] = cached["score"], cached["who"], cached["big"]
        else:
            it["consumer_score"], it["affects"], it["big"] = None, "", False
            todo.append(it)
    if not todo:
        return
    lines = "\n".join("%d. %s | %s" % (i + 1, s["title"], (s.get("summary") or "")[:200])
                      for i, s in enumerate(todo))
    try:
        text = writer.chat(cfg, [{"role": "system", "content": _RELEVANCE_SYSTEM},
                                 {"role": "user", "content": lines}],
                           temperature=0,
                           model=cfg.get("news.relevance_model") or cfg.get("llm.model") or None)
    except Exception as e:  # noqa: BLE001
        log.warning("Relevance scoring failed: %s", type(e).__name__)
        return
    for it, r in zip(todo, _parse_relevance(text, len(todo))):
        if r is None:
            continue
        it["consumer_score"], it["affects"], it["big"] = r["score"], r["who"], r["big"]
        db.set_relevance(conn, it["url"], r["score"], r["who"], r["big"], RELEVANCE_VERSION)


def _age_hours(published: str | None) -> float | None:
    try:
        ts = calendar.timegm(time.strptime(published, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None
    return max(0.0, (time.time() - ts) / 3600)


def rank_candidates(cfg, conn: sqlite3.Connection, candidates: list[dict]) -> list[dict]:
    """Order candidates for the story picker. audience 'pro' returns the input order untouched
    (no model call). Otherwise rank = w*relevance/10 + (1-w)*freshness (mixed uses half the
    weight); unknown relevance counts as 5, a 'big' story is lifted to at least big_story_floor."""
    audience = str(cfg.get("news.audience", "consumer") or "consumer").lower()
    if audience == "pro" or not candidates:
        return list(candidates)
    score_relevance(cfg, conn, candidates)
    w = float(cfg.get("news.consumer_weight", 0.7))
    if audience == "mixed":
        w /= 2
    floor = float(cfg.get("news.big_story_floor", 7))
    max_age = float(cfg.get("news.max_age_hours", 36)) or 36.0
    pool = list(candidates)
    if audience == "consumer":
        min_score = cfg.get("news.min_consumer_score", 3)
        kept = [c for c in pool if c.get("consumer_score") is None or c["consumer_score"] >= int(min_score)]
        if kept:
            pool = kept

    def rank(c: dict) -> float:
        sc = c.get("consumer_score")
        eff = 5.0 if sc is None else float(sc)
        if c.get("big"):
            eff = max(eff, floor)
        age = _age_hours(c.get("published"))
        fresh = 0.5 if age is None else max(0.0, 1 - age / max_age)
        return w * eff / 10 + (1 - w) * fresh

    return sorted(pool, key=lambda c: -rank(c))
