"""Shorts v2 visuals: one LLM call for the Worry Meter and 0-3 illustrative scenes, plus pure validation.

Reuses the recap validators. Nothing here raises: a bad item is dropped and the reason lands in `dropped`.
"""
from __future__ import annotations

import logging
import re

from . import cvedata, recap_visuals as rv, tags as tagmod, writer

log = logging.getLogger("cybershorts")

SCENE_TYPES = ("scam", "stat", "flow", "cve", "terminal", "headline")
LLM_SCENE_TYPES = tuple(t for t in SCENE_TYPES if t != "cve")  # cve is scheduled automatically from the card
DEFAULT_SCENES = list(SCENE_TYPES)
MAX_KEPT = 4


def _v2(cfg, key: str, default):
    try:
        v = cfg.get(f"shorts_v2.{key}", default)
    except Exception:  # noqa: BLE001
        return default
    return default if v is None else v


def _allowed(cfg) -> list[str]:
    raw = _v2(cfg, "scenes", DEFAULT_SCENES)
    if not isinstance(raw, (list, tuple)):
        raw = DEFAULT_SCENES
    out = [s for s in (str(x).strip().lower() for x in raw) if s in LLM_SCENE_TYPES]
    return list(dict.fromkeys(out))


def _soft_facts(s: str, source: str) -> tuple[bool, str]:
    """rv.facts_ok after lower-casing the first letter of the string and of each sentence, so a capitalised
    first word ("Common", "Delete") is not mistaken for a name. Numbers, CVEs, versions, dates and
    mid-sentence names are still checked."""
    t = re.sub(r"^(\s*)([A-Z])", lambda m: m.group(1) + m.group(2).lower(), str(s or ""))
    t = re.sub(r"([.;:!?·]\s*)([A-Z])", lambda m: m.group(1) + m.group(2).lower(), t)
    return rv.facts_ok(t, source)


def _has_phone(s) -> bool:
    t = cvedata.CVE_RE.sub(" ", str(s or ""))
    t = rv._VERSION_RE.sub(" ", t)
    return rv._PHONE_RE.search(t) is not None


def _strings(body: dict) -> list[str]:
    """Every string that can reach the screen for one scene body."""
    out: list[str] = []

    def add(v):
        if isinstance(v, str):
            out.append(v)

    for k in ("text", "title", "value", "label", "context", "sender", "subject", "body", "fixed_in", "channel"):
        add(body.get(k))
    for k in ("flags", "arrows"):
        for v in body.get(k) or []:
            add(v)
    for n in body.get("nodes") or []:
        if isinstance(n, dict):
            add(n.get("label"))
            add(n.get("sub"))
        else:
            add(n)
    for ln in body.get("lines") or []:
        add(ln.get("text") if isinstance(ln, dict) else ln)
    return out


def source_text(story: dict, card=None) -> str:
    story = story or {}
    src = f"{story.get('title', '')}\n{story.get('summary', '')}".strip()
    article = str(story.get("article") or "").strip()
    if article:
        src = f"{src}\n\n{article}"
    extra = rv._card_text(card)
    return f"{src}\n{extra}".strip() if extra else src


def _paras(script: str) -> list[str]:
    return tagmod.split_paragraphs(tagmod.strip_tags(script or ""))


def prompt(cfg, story: dict, data: dict) -> list[dict]:
    data = data or {}
    card = data.get("card") if isinstance(data.get("card"), dict) else None
    paras = _paras(str(data.get("script") or ""))
    n = len(paras)
    numbered = "\n".join(f"[P{i}] {p}" for i, p in enumerate(paras, 1))
    scenes = _allowed(cfg)
    worry = bool(_v2(cfg, "worry_meter", True))
    system = (
        "You design the on-screen graphics for a short vertical IT and security news video. The audience is "
        "everyday consumers, not IT staff. The script is already written; you add a Worry Meter and a few "
        "illustrative scenes that match it.\n"
        "Strict rules:\n"
        "- Use ONLY facts from the source material: no invented numbers, names, CVE ids, versions or dates. "
        "Every number you show must come from the source.\n"
        "- Worry scale: 1 = nothing to do, 2 = low risk, 3 = common risk, act if it applies to you, "
        "4 = serious, 5 = act now / widespread active exploitation. Calibrate: most consumer stories are 2-3; "
        "4 when many people are affected and harm is likely; 5 only for confirmed widespread active "
        "exploitation needing action today.\n"
        "- The worry label is a few words saying why (max 40 chars). Label and action in sentence case; no "
        "product or company names unless they appear in the source.\n"
        "- The worry action is ONE concrete, safe step a normal person can take (max 70 chars). No links, no "
        "phone numbers, no site names, no commands. The worry action must be the same step the script gives in "
        "P%d, shortened.\n"
        "- Scam examples are illustrative, not real messages: use {link} wherever a link would be, and never "
        "write a real phone number, email address or domain.\n"
        "- Terminal lines are dramatized, generic and harmless: no real commands or tools, IPs, domains, URLs, "
        "payloads or code.\n"
        "- Scenes only anchor to paragraphs 2 to %d (never the first or last paragraph). Every cue is 3 to 8 "
        "consecutive words copied exactly from that paragraph.\n"
        "- Pick 0 to 3 scenes; fewer is fine when nothing fits. Keep all text short.\n"
        "Reply with JSON only, no prose." % (max(1, n - 1), max(2, n - 1))
    )
    schema = (
        '{"worry": {"level": 1-5, "label": "<=40 chars why", "action": "<=70 chars, ONE concrete action"},\n'
        ' "scenes": [ {"type": T, "para": 2, "cue": "3-8 consecutive words", ...fields} ]  (0-3)}\n'
        "Scene types allowed: %s.\n"
        "Scene fields by type:\n"
        '- scam: "channel": "sms"|"email", "sender": <=24, optional "subject", "body": <=110 with {link} for '
        'links, "flags": up to 3 red flags <=14 chars each\n'
        '- stat: "value" (exactly as written in the source, e.g. "4,000", "70%%"), "label" (<=40), optional '
        '"context" (<=40)\n'
        '- flow: "title" (<=28), "nodes": [{"label": <=14, "sub": <=22}] (2-4), "arrows": [labels <=14] '
        '(nodes minus 1), optional "fixed_in" (a version from the source)\n'
        '- terminal: "title" (<=30), "lines": [{"kind": "cmd"|"out"|"alert", "text": <=44}] (3-7, at least one '
        'cmd)\n'
        '- headline: "text" (<=48)\n'
    ) % ", ".join(scenes or ["none"])
    if not worry:
        schema += 'Omit "worry" entirely.\n'
    user = (f"SOURCE MATERIAL:\n{source_text(story, card)}\n\n"
            f"SCRIPT (numbered paragraphs):\n{numbered}\n\nReturn JSON in this shape:\n{schema}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse(raw: str) -> dict:
    obj = writer.extract_json(raw)
    if "worry" not in obj and "scenes" not in obj:
        raise ValueError("shorts visuals JSON has neither 'worry' nor 'scenes'")
    return obj


def clean_worry(raw, ctx):
    """{"level","label","action"} or None. Never raises."""
    try:
        if not isinstance(raw, dict):
            return None
        lv = raw.get("level")
        if isinstance(lv, bool):
            ctx.drop("worry", "bad level")
            return None
        try:
            if isinstance(lv, str):
                if not re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", lv):
                    raise ValueError
                lv = float(lv)
            if not isinstance(lv, (int, float)) or lv != lv or lv in (float("inf"), float("-inf")):
                raise ValueError
            level = max(1, min(5, int(round(lv))))
        except (TypeError, ValueError, OverflowError):
            ctx.drop("worry", "bad level")
            return None
        label = ctx.text(raw.get("label"), 40, "worry label", facts=False) or ""
        if label and _has_phone(raw.get("label")):
            ctx.drop("worry label", "phone-like number")
            label = ""
        if label:
            ok, why = _soft_facts(label, ctx.source)
            if not ok:
                ctx.drop("worry label", why)
                label = ""
        action = ""
        if rv._clean_str(raw.get("action")):
            a, why = rv._fit(raw.get("action"), 70)
            if a is None:
                ctx.drop("worry action", why)
            else:
                full = rv._clean_str(raw.get("action"))
                bad = rv.host_ioc(full) or rv.host_ioc(a)
                if bad:
                    ctx.drop("worry action", f"host/ioc ({bad})")
                elif _has_phone(full):
                    ctx.drop("worry action", "phone-like number")
                else:
                    ok, why = _soft_facts(a, ctx.source)
                    if ok:
                        action = a
                    else:
                        ctx.drop("worry action", why)
        return {"level": level, "label": label, "action": action}
    except Exception as e:  # noqa: BLE001
        ctx.drop("worry", type(e).__name__)
        return None


def _scam(ctx, sc: dict, what: str):
    out = rv.SCENE_VALIDATORS["scam"](ctx, sc, what)
    if out is None:
        return None
    body, why = rv._fit(out.get("body"), 110)
    if body is None:
        ctx.drop(what, f"body {why}")
        return None
    out["body"] = body
    flags = []
    for j, f in enumerate(out.get("flags") or [], 1):
        s, why = rv._fit(f, 14)
        if s is None:
            ctx.drop(f"{what} flag {j}", why)
            continue
        flags.append(s)
    out["flags"] = flags
    return out


def _headline(ctx, sc: dict, what: str):
    t = ctx.text(sc.get("text"), 48, what + " text")
    return {"text": t} if t else None


def clean(raw, source: str, script: str, cfg) -> dict:
    """{"worry": {...}|None, "scenes": [...], "dropped": [...]}. Never raises."""
    try:
        return _clean(raw, source, script, cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("shorts clean failed: %s", type(e).__name__)
        return {"worry": None, "scenes": [], "dropped": [f"all: {type(e).__name__}"]}


def _clean(raw, source, script, cfg) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    ctx = rv._Ctx(str(source or ""), tagmod.strip_tags(str(script or "")))
    n = len(_paras(script))
    worry = None
    if bool(_v2(cfg, "worry_meter", True)):
        if raw.get("worry") is not None:
            worry = clean_worry(raw.get("worry"), ctx)
    allowed = _allowed(cfg)
    scenes: list[dict] = []
    items = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
    for i, sc in enumerate(items, 1):
        what = f"scene {i}"
        if not isinstance(sc, dict):
            ctx.drop(what, "not an object")
            continue
        typ = str(sc.get("type") or "").strip().lower()
        if typ not in allowed:
            ctx.drop(what, f"type {typ!r} not allowed")
            continue
        a = ctx.anchor(sc, what)
        if not a:
            continue
        para, cue = a
        if not 2 <= para <= n - 1:
            ctx.drop(what, f"para {para} not in 2..{n - 1}")
            continue
        if typ == "scam":
            body = _scam(ctx, sc, f"{what} scam")
        elif typ == "headline":
            body = _headline(ctx, sc, f"{what} headline")
        else:
            body = rv.SCENE_VALIDATORS[typ](ctx, sc, f"{what} {typ}")
        if body is None:
            continue
        if any(_has_phone(t) for t in _strings(body)):
            ctx.drop(what, "phone-like number")
            continue
        if len(scenes) >= MAX_KEPT:
            ctx.drop(what, "over scene limit")
            continue
        scenes.append({"type": typ, "para": para, "cue": cue, **body})
    return {"worry": worry, "scenes": scenes, "dropped": ctx.dropped}


def write_shorts_visuals(cfg, story: dict, data: dict):
    """The LLM call. Returns the stored dict or None (disabled, failure, or nothing valid). Never raises."""
    try:
        if not bool(_v2(cfg, "enabled", True)):
            return None
        data = data or {}
        script = str(data.get("script") or "")
        if len(_paras(script)) < 3:
            return None
        card = data.get("card") if isinstance(data.get("card"), dict) else None
        messages = prompt(cfg, story, data)
        model = str(_v2(cfg, "model", "") or "").strip() or None
        try:
            timeout = float(_v2(cfg, "timeout_seconds", 45))
        except (TypeError, ValueError):
            timeout = 45.0
        raw = None
        for attempt in range(2):
            text = writer.chat(cfg, messages, temperature=0.4, model=model, timeout=timeout, retries=1)
            try:
                raw = parse(text)
                break
            except ValueError as e:
                log.warning("Shorts visuals parse failed (attempt %d): %s", attempt + 1, e)
        if raw is None:
            return None
        res = clean(raw, source_text(story, card), script, cfg)
        if not res["scenes"] and not res["worry"]:
            return None
        out: dict = {"v": 1}
        if res["worry"]:
            out["worry"] = res["worry"]
        out["scenes"] = res["scenes"]
        out["dropped"] = res["dropped"]
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("Shorts visuals failed: %s", type(e).__name__)
        return None
