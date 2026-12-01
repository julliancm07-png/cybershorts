"""Shorts v2 motion matrix: every Dialogue line built for each scene type and the Worry Meter, with motion on.

Checks from PLAN-shorts-v2-motion.md (Goal 1 / T4b): lines parse, sit inside their scene window, carry exactly one
\\fad in the first override block, never scale above 100 %, and keep the resting \\pos y inside the caption band
(scrim veils excepted)."""
import re

import pytest

from cybershorts import shorts_scenes as SS

W, H = 1080, 1920
SCAM = {"type": "scam", "channel": "sms", "sender": "Toll Services", "body": "Final notice: you owe $4.15 in unpaid "
        "tolls. Pay today to avoid a $50 late fee: {link}", "flags": ["Urgent deadline", "Tiny amount", "Strange link"]}
STAT = {"type": "stat", "value": "10,000", "label": "fake toll texts reported", "context": "in one week"}
FLOW = {"type": "flow", "title": "How the attack works", "nodes": [
    {"label": "Phishing email", "sub": "fake invoice"}, {"label": "Macro runs"}, {"label": "Data stolen", "sub": "x"}],
    "arrows": ["opens file", "silently"], "fixed_in": "3.2.1"}
TERM = {"type": "terminal", "title": "Check your version", "lines": [
    {"kind": "cmd", "text": "acme --version"}, {"kind": "out", "text": "Acme VPN 3.1.0"},
    {"kind": "alert", "text": "VULNERABLE: update now"}]}
HEAD = {"type": "headline", "text": "Hackers hit 40 hospitals overnight"}
CVE = {"type": "cve", "card": {"cve_id": "CVE-2025-12345", "cvss": 9.8, "severity": "Critical",
       "products": ["Acme VPN", "Acme Edge"], "exploited": True, "patch_available": True}}
WORRY = {"level": 3, "label": "Common scam, costs you if you click",
         "action": "Delete the text. Pay tolls only on the official toll site.", "s": 31.0, "e": 35.5}

# (name, scene dict or None for the meter, s, e)
CASES = [
    ("scam", dict(SCAM, s=3.0, e=7.5), 3.0, 7.5),
    ("stat", dict(STAT, s=8.5, e=11.5), 8.5, 11.5),
    ("flow", dict(FLOW, s=12.5, e=17.0), 12.5, 17.0),
    ("terminal", dict(TERM, s=18.0, e=22.0), 18.0, 22.0),
    ("headline", dict(HEAD, s=23.0, e=25.5), 23.0, 25.5),
    ("cve", dict(CVE, s=26.0, e=30.0), 26.0, 30.0),
    ("worry", None, 31.0, 35.5),
]

# Dialogue prefix up to and including the first override block: layer, start, end, style, text head.
DIALOGUE = re.compile(r"^Dialogue: (\d+),(\d+):(\d\d):(\d\d)\.(\d\d),(\d+):(\d\d):(\d\d)\.(\d\d),Default,,0,0,0,,"
                      r"\{([^{}]*)\}(.*)$")
POS = re.compile(r"\\pos\((-?[\d.]+),(-?[\d.]+)\)")
MOVE = re.compile(r"\\move\((-?[\d.]+),(-?[\d.]+),(-?[\d.]+),(-?[\d.]+)")
SCALE = re.compile(r"\\fsc[xy](\d+(?:\.\d+)?)")


class Cfg:
    """Config stub with motion on; every other shorts_v2 key takes the plan default."""

    def __init__(self, **v2):
        base = {"scrim_opacity": 0.6, "motion": True, "ease_in_ms": 350, "ease_out_ms": 300, "stagger_ms": 70,
                "slide_px": 60}
        self.raw = {"shorts_v2": {**base, **v2}}

    def get(self, dotted, default=None):
        cur = self.raw
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur


def cs(h, m, s, c):
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 100 + int(c)


def build(name, sc, s, e):
    cfg = Cfg()
    if sc is None:
        under, over = SS.events([], WORRY, cfg, W, H)
    else:
        under, over = SS.events([sc], None, cfg, W, H)
    assert over, f"{name}: no foreground lines built"
    return under, over


@pytest.mark.parametrize("name,sc,s,e", CASES, ids=[c[0] for c in CASES])
def test_dialogue_lines(name, sc, s, e):
    under, over = build(name, sc, s, e)
    s_cs, e_cs = round(s * 100), round(e * 100)

    for line in under + over:
        m = DIALOGUE.match(line)
        assert m, f"{name}: does not parse: {line}"
        st = cs(*m.group(2, 3, 4, 5))
        en = cs(*m.group(6, 7, 8, 9))
        assert s_cs <= st < en <= e_cs, f"{name}: outside [{s}, {e}]: {line}"

    parsed = [DIALOGUE.match(line) for line in over]
    keys = [(m.group(1), (POS.search(m.group(10)) or MOVE.search(m.group(10))).group(0)) for m in parsed]
    spans = [(cs(*m.group(2, 3, 4, 5)), cs(*m.group(6, 7, 8, 9))) for m in parsed]
    for i, line in enumerate(over):
        m = parsed[i]
        blk = m.group(10)

        # exactly one \fad in the first override block; the only exception is a count-up chain middle, which
        # the plan leaves untouched (no \fad), so it is recognised by its neighbours on the same layer and anchor
        nfad = blk.count("\\fad(")
        if nfad == 0:
            prev_end = [j for j, (k, sp) in enumerate(zip(keys, spans)) if j != i and k == keys[i]
                        and sp[1] == spans[i][0]]
            next_st = [j for j, (k, sp) in enumerate(zip(keys, spans)) if j != i and k == keys[i]
                       and sp[0] == spans[i][1]]
            assert prev_end and next_st, f"{name}: no \\fad and not a chain middle: {line}"
        else:
            assert nfad == 1, f"{name}: fad count {nfad} in first block: {line}"

        # no scale above 100
        for v in SCALE.findall(line):
            assert float(v) <= 100, f"{name}: scale {v} > 100: {line}"

        # resting y inside the caption band (scrim veils are in `under`, not checked here)
        pos = POS.search(blk)
        if pos:
            y = float(pos.group(2))
        else:
            mv = MOVE.search(blk)
            assert mv, f"{name}: no \\pos or \\move: {line}"
            y = float(mv.group(4))
        assert 280 <= y <= 1300, f"{name}: rest y {y} outside 280-1300: {line}"
