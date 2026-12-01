"""Shorts v2 motion: Goal 1 (graphics in/out) of PLAN-shorts-v2-motion.md."""
import re
import unittest
import unittest.mock

from cybershorts import recap_scenes as RS, shorts_scenes as SS

W, H = 1080, 1920
SCAM = {"type": "scam", "channel": "sms", "sender": "Toll Services", "body": "Final notice: you owe $4.15 in unpaid "
        "tolls. Pay today to avoid a $50 late fee: {link}", "flags": ["Urgent deadline", "Tiny amount", "Strange link"]}
STAT = {"type": "stat", "value": "10,000", "label": "fake toll texts reported", "context": "in one week"}
FLOW = {"type": "flow", "title": "How the attack works", "nodes": [
    {"label": "Phishing email", "sub": "fake invoice"}, {"label": "Macro runs"}, {"label": "Data stolen", "sub": "x"}],
    "arrows": ["opens file", "silently"], "fixed_in": "3.2.1"}
TERM = {"type": "terminal", "title": "Check", "lines": [{"kind": "cmd", "text": "acme --version"},
        {"kind": "out", "text": "Acme VPN 3.1.0"}, {"kind": "alert", "text": "VULNERABLE: update now"}]}
HEAD = {"type": "headline", "text": "Hackers hit 40 hospitals overnight"}
CVE = {"type": "cve", "card": {"cve_id": "CVE-2025-12345", "cvss": 9.8, "severity": "Critical",
       "products": ["Acme VPN"], "exploited": True, "patch_available": True}}
WORRY = {"level": 3, "label": "Common scam", "action": "Delete the text."}
SCENES = [(SCAM, 3.0, 7.5), (STAT, 8.5, 11.5), (FLOW, 12.5, 17.0), (TERM, 18.0, 22.0), (HEAD, 23.0, 25.5),
          (CVE, 26.0, 30.0)]
M = SS.Motion(350, 300, 70, 60.0, 24.0)
LINE = re.compile(r"^Dialogue: (\d+),(\d+):(\d\d):(\d\d)\.(\d\d),(\d+):(\d\d):(\d\d)\.(\d\d),Default,,0,0,0,,\{([^{}]*)\}")


class Cfg:
    def __init__(self, **kw):
        self.d = {"shorts_v2": dict(kw)}

    def get(self, k, default=None):
        cur = self.d
        for p in k.split("."):
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return default
        return cur


def cs(h, m, s, c):
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 100 + int(c)


def parse(line):
    mt = LINE.match(line)
    assert mt, line
    g = mt.groups()
    return int(g[0]), cs(*g[1:5]), cs(*g[5:9]), g[9]


def built(sc, s, e):
    th = RS.theme(None)
    return SS.VBUILDERS[sc["type"]](sc, s, e, th)


def all_cases():
    th = RS.theme(None)
    for sc, s, e in SCENES:
        yield sc["type"], SS.VBUILDERS[sc["type"]](sc, s, e, th), s, e
    yield "worry", SS.worry_meter(WORRY, 31.0, 35.5, th, motion=True), 31.0, 35.5


class MotionCfg(unittest.TestCase):
    def test_default_off(self):
        self.assertIsNone(SS.motion_cfg(Cfg()))
        self.assertIsNone(SS.motion_cfg(Cfg(motion=False)))
        self.assertIsNone(SS.motion_cfg(Cfg(motion="yes")))

    def test_values_and_clamps(self):
        m = SS.motion_cfg(Cfg(motion=True))
        self.assertEqual((m.in_ms, m.out_ms, m.stagger_ms, m.slide_px, m.rise_px), (350, 300, 70, 60, 24))
        m = SS.motion_cfg(Cfg(motion=True, ease_in_ms=5, ease_out_ms=9999, stagger_ms=500, slide_px=999))
        self.assertEqual((m.in_ms, m.out_ms, m.stagger_ms, m.slide_px), (150, 600, 150, 120))
        m = SS.motion_cfg(Cfg(motion=True, ease_in_ms="junk", slide_px=-5))
        self.assertEqual((m.in_ms, m.slide_px, m.rise_px), (350, 0, 0))


class Off(unittest.TestCase):
    def test_events_identical_without_motion(self):
        scenes = [dict(sc, s=s, e=e) for sc, s, e in SCENES]
        worry = dict(WORRY, s=31.0, e=35.5)
        th = RS.theme(None)
        for cfg in (Cfg(), Cfg(motion=False)):
            under, over = SS.events(scenes, worry, cfg, W, H)
            exp_o = []
            for sc in scenes:
                exp_o += SS.VBUILDERS[sc["type"]](sc, sc["s"], sc["e"], th)
            exp_o += SS.worry_meter(worry, 31.0, 35.5, th, W)
            self.assertEqual(over, exp_o)
            exp_u = []
            for s, e in [(x["s"], x["e"]) for x in scenes] + [(31.0, 35.5)]:
                exp_u += SS.scrim(s, e, W, H, 0.6)
            self.assertEqual(under, exp_u)
            self.assertTrue(all("\\fad(200,150)" in u for u in under))

    def test_worry_meter_false_identical(self):
        th = RS.theme(None)
        self.assertEqual(SS.worry_meter(WORRY, 31, 35.5, th), SS.worry_meter(WORRY, 31, 35.5, th, 1080, motion=False))
        self.assertTrue(any("fscx115" in x for x in SS.worry_meter(WORRY, 31, 35.5, th)))

    def test_scrim_none_matches_default(self):
        self.assertEqual(SS.scrim(3, 7.5, W, H, 0.6, fade=None), SS.scrim(3, 7.5, W, H, 0.6))


class Scrim(unittest.TestCase):
    def test_fade(self):
        ln = SS.scrim(3.0, 7.5, W, H, 0.6, fade=(350, 300))[0]
        self.assertIn("\\1a&HFF&\\t(0,350,0.5,\\1a&H66&)\\t(4200,4500,2,\\1a&HFF&)", ln)
        self.assertNotIn("\\fad", ln)

    def test_events_uses_fade(self):
        under, _ = SS.events([dict(SCAM, s=3.0, e=7.5)], None, Cfg(motion=True), W, H)
        self.assertIn("\\t(0,350,0.5,\\1a&H66&)\\t(4200,4500,2,", under[0])


class Animate(unittest.TestCase):
    def test_one_fad_and_exit(self):
        for name, lines, s, e in all_cases():
            out = SS.animate(lines, s, e, M)
            self.assertEqual(len(out), len(lines), name)
            e_cs = round(e * 100)
            for l in out:
                layer, st, en, blk = parse(l)
                self.assertLessEqual(len(re.findall(r"\\fad\(", blk)), 1, l)
                if en == e_cs and "\\fad(" in blk:
                    T = (en - st) * 10
                    fo = int(re.search(r"\\fad\((\d+),(\d+)\)", blk).group(2))
                    self.assertEqual(fo, min(300, T // 2), l)
                    self.assertIn(f"\\t({T - fo},{T},2,", blk, l)

    def test_dialogue_card_example(self):
        l = SS.animate(["Dialogue: 4,0:00:01.20,0:00:05.80,Default,,0,0,0,,{\\an7\\pos(90,990)\\bord0\\shad0\\1c&H1E3A14&"
                        "\\1a&H00&\\fad(200,0)\\p1}m 0 0 l 10 0 10 10 0 10"], 1.0, 5.8, M)[0]
        self.assertIn("{\\an7\\pos(90,990)\\org(-19910,990)\\frz-0.17189\\t(0,350,0.5,\\frz0)"
                      "\\t(4300,4600,2,\\frz0.06875)\\bord0\\shad0\\1c&H1E3A14&\\1a&H00&\\fad(280,300)\\p1}", l)

    def test_chain_members(self):
        th = RS.theme(None)
        lines = SS.animate(SS.VBUILDERS["stat"](STAT, 8.5, 11.5, th), 8.5, 11.5, M)
        recs = [parse(l) for l in lines]
        by = {}
        for i, (ly, st, en, blk) in enumerate(recs):
            m = re.search(r"\\an8\\pos\((\d+),(\d+)\)", blk)
            if ly == 4 and m and "fs" in blk:
                by.setdefault(m.groups(), []).append((st, en, blk))
        chain = max(by.values(), key=len)
        chain.sort()
        self.assertGreaterEqual(len(chain), 3)
        for k, (st, en, blk) in enumerate(chain):
            if k == 0:
                self.assertIn("\\fad(", blk)
                self.assertNotIn("\\frz", blk)
            elif k < len(chain) - 1:
                self.assertNotIn("\\frz", blk)
                self.assertNotIn("\\fad", blk)
            else:
                self.assertIn("\\fad(0,300)", blk)
                self.assertNotIn("\\frz-", blk)
                self.assertIn("\\t(", blk)
        # chain timing untouched
        for a, b in zip(chain, chain[1:]):
            self.assertEqual(a[1], b[0])

    def test_clip_lines_no_entrance_frz(self):
        for name, lines, s, e in all_cases():
            for l in SS.animate(lines, s, e, M):
                _, st, en, blk = parse(l)
                if "\\clip(" in blk:
                    self.assertNotRegex(blk, r"\\frz-")
                    if en == round(e * 100):
                        self.assertRegex(blk, r"\\t\(\d+,\d+,2,\\clip\(")
                        self.assertRegex(blk, r"\\t\(\d+,\d+,2,\\frz0\.0")
                        # the exit clip \t must come after the builder's own \clip / \t(..\clip..), before \p1
                        ex = [m_ for m_ in re.finditer(r"\\t\(\d+,\d+,2,\\clip\(", blk)]
                        self.assertEqual(len(ex), 1, blk)
                        own = [m_.start() for m_ in re.finditer(r"\\clip\(", blk)
                               if m_.start() != ex[0].end() - len("\\clip(")]
                        self.assertTrue(own and max(own) < ex[0].start(), blk)
                        if "\\p1" in blk:
                            self.assertLess(ex[0].start(), blk.index("\\p1"))

    def test_worry_clip_fill_and_count(self):
        th = RS.theme(None)
        raw = SS.worry_meter(WORRY, 31, 35.5, th, motion=True)
        fills = [l for l in raw if "\\clip(" in l]
        self.assertEqual(len(fills), 3)
        self.assertTrue(all(",690)\\t(0,300,0.5,\\clip(" in l for l in fills))
        starts = [parse(l)[1] for l in fills]
        self.assertEqual(starts, sorted(starts))
        counts = [l for l in raw if re.search(r"\}[123]/5$", l)]
        self.assertEqual(len(counts), 3)
        self.assertEqual([l[-3:] for l in counts], ["1/5", "2/5", "3/5"])
        self.assertEqual(parse(counts[-1])[2], round(35.5 * 100))
        for a, b in zip(counts, counts[1:]):
            self.assertEqual(parse(a)[2], parse(b)[1])

    def test_stagger_panels_first(self):
        for sc, s, e in [(STAT, 8.5, 11.5), (SCAM, 3.0, 7.5), (FLOW, 12.5, 17.0)]:
            raw = built(sc, s, e)
            out = SS.animate(raw, s, e, M)
            pr = [SS._parse(i, r) for i, r in enumerate(raw)]
            groups = {}
            for p, o in zip(pr, out):
                groups.setdefault(p.st, []).append((p, parse(o)[1] - p.st))
            for st, grp in groups.items():
                panels = [d for p, d in grp if p.panel]
                others = [d for p, d in grp if not p.panel]
                self.assertTrue(all(d == 0 for d in panels))  # panels: rank 0, no delay
                if panels and others:
                    self.assertGreaterEqual(min(others), max(panels))
            for r, o in zip(raw, out):
                self.assertGreaterEqual(parse(o)[1], parse(r)[1])
                self.assertEqual(parse(o)[2], parse(r)[2])
                self.assertLessEqual(parse(o)[1] - parse(r)[1], 28)
            # whole list: inside a start group the delay never decreases with the y bucket
            for st, grp in groups.items():
                cand = [(int(p.y // 48), d) for p, d in grp if not p.panel and p.chain is None]
                for ya, da in cand:
                    for yb, db in cand:
                        if ya < yb:
                            self.assertLessEqual(da, db)

    def test_text_never_starts_before_its_card(self):
        for name, lines, s, e in all_cases():
            out = SS.animate(lines, s, e, M)
            raw_p = [SS._parse(i, l) for i, l in enumerate(lines)]
            out_p = [SS._parse(i, l) for i, l in enumerate(out)]
            for q, qo in zip(raw_p, out_p):
                if q is None or q.box is None:
                    continue
                x0, y0, x1, y1 = q.box
                for p, po in zip(raw_p, out_p):
                    if p is None or p.box is not None or p.st < q.st:
                        continue
                    if x0 <= p.x <= x1 and y0 <= p.y <= y1:
                        self.assertGreaterEqual(po.st, qo.st, (name, lines[p.i][:90]))
        # regression: flow node 3 label sat in an earlier y bucket than its card
        raw = built(FLOW, 12.5, 17.0)
        out = SS.animate(raw, 12.5, 17.0, M)
        lab = next(i for i, l in enumerate(raw) if l.endswith("}Data stolen"))
        card = next(i for i in range(lab, -1, -1) if "\\bord4" in raw[i])
        self.assertGreaterEqual(parse(out[lab])[1], parse(out[card])[1])

    def test_worry_levels_unlit_and_counts_fade_only(self):
        th = RS.theme(None)
        for level in (1, 3, 5):
            raw = SS.worry_meter({**WORRY, "level": level}, 31.0, 35.5, th, motion=True)
            self.assertTrue(any("\\noslide" in l for l in raw))
            out = SS.animate(raw, 31.0, 35.5, M)
            self.assertFalse(any("noslide" in l for l in out))
            blocks = [(r, o) for r, o in zip(raw, out) if parse(r)[0] == 6]
            self.assertEqual(len(blocks), 5)
            for i, (r, o) in enumerate(blocks):
                _, st, _, blk = parse(o)
                self.assertEqual(st, parse(r)[1])  # lit and unlit blocks never get a stagger delay
                self.assertNotRegex(blk, r"\\frz-")
                if i >= level:  # unlit: fade only, then the normal exit rise
                    self.assertRegex(blk, r"\\fad\(\d+,\d+\)")
            counts = [(r, o) for r, o in zip(raw, out) if re.search(r"\}\d/5$", r)]
            self.assertEqual(len(counts), level)
            for r, o in counts:
                self.assertEqual(parse(o)[1], parse(r)[1])
                self.assertNotRegex(parse(o)[3], r"\\frz-")
                if level == 1:
                    self.assertRegex(parse(o)[3], r"\\fad\(\d+,\d+\)")
            last = parse(counts[-1][1])
            self.assertEqual(last[2], round(35.5 * 100))
            self.assertRegex(last[3], r"\\fad\(\d+,300\)")  # exits like any line that ends the scene

    def test_animate_failure_strips_marker(self):
        th = RS.theme(None)
        raw = SS.worry_meter(WORRY, 31.0, 35.5, th, motion=True)
        with unittest.mock.patch.object(SS, "_animate", side_effect=RuntimeError):
            got = SS.animate(raw, 31.0, 35.5, M)
        self.assertFalse(any("noslide" in l for l in got))
        self.assertEqual(len(got), len(raw))

    def test_no_scale_above_100(self):
        for name, lines, s, e in all_cases():
            for l in SS.animate(lines, s, e, M):
                for v in re.findall(r"\\fsc[xy](\d+)", l):
                    self.assertLessEqual(int(v), 100, l)
        pop = ["Dialogue: 5,0:00:01.00,0:00:04.00,Default,,0,0,0,,{\\an5\\pos(5,500)\\t(0,200,\\fscx104\\fscy104)"
               "\\t(200,320,\\fscx100\\fscy100)\\p1}m 0 0"]
        self.assertIn("\\fscx88\\fscy88\\t(0,320,0.5,\\fscx100\\fscy100)", SS.animate(pop, 0.0, 4.0, M)[0])

    def test_within_window_and_band(self):
        for name, lines, s, e in all_cases():
            for l in SS.animate(lines, s, e, M):
                _, st, en, blk = parse(l)
                self.assertGreaterEqual(st, round(s * 100))
                self.assertLessEqual(en, round(e * 100))
                self.assertLess(st, en)
                m = re.search(r"\\pos\((-?[\d.]+),(-?[\d.]+)\)", blk)
                self.assertGreaterEqual(float(m.group(2)), SS.BAND[0] - 40, l)
                self.assertLessEqual(float(m.group(2)), SS.BAND[1], l)

    def test_junk_never_raises(self):
        junk = ["", "garbage", "Dialogue: x", "Dialogue: 1,bad,time,Default,,0,0,0,,{\\pos(1,2)}x",
                "Dialogue: 1,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\pos(a,b)}x",
                "Dialogue: 1,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an5}nopos", None, 5,
                "Dialogue: 1,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\move(1,2)\\pos(3,4)}x"]
        out = SS.animate(junk, 0.0, 5.0, M)
        self.assertEqual(len(out), len(junk))
        self.assertEqual(out[:3], junk[:3])
        self.assertEqual(SS.animate([], 0, 1, M), [])
        self.assertEqual(SS.animate(junk, "x", None, M), junk)

    def test_pure(self):
        raw = built(SCAM, 3.0, 7.5)
        keep = list(raw)
        a = SS.animate(raw, 3.0, 7.5, M)
        self.assertEqual(raw, keep)
        self.assertEqual(a, SS.animate(raw, 3.0, 7.5, M))

    def test_headline_move_rewritten(self):
        raw = built(HEAD, 23.0, 25.5)
        self.assertTrue(any("\\move(" in l for l in raw))
        out = SS.animate(raw, 23.0, 25.5, M)
        mv = [l for l in out if "\\an8" in l and "\\fs" in l and "\\org(" in l]
        self.assertTrue(mv)
        self.assertFalse(any("\\move(" in l for l in mv))


class Events(unittest.TestCase):
    def test_motion_on_changes_and_blur_windows(self):
        scenes = [dict(sc, s=s, e=e) for sc, s, e in SCENES]
        worry = dict(WORRY, s=31.0, e=35.5)
        _, over = SS.events(scenes, worry, Cfg(motion=True), W, H)
        self.assertTrue(any("\\frz" in l for l in over))
        wins = SS.blur_windows(scenes, worry)
        self.assertEqual(wins, sorted(wins))
        self.assertEqual(wins[0], (3.0, 7.5))
        self.assertEqual(wins[-1], (31.0, 35.5))
        self.assertEqual(SS.blur_windows([dict(SCAM, s=1, e=3), dict(STAT, s=2.5, e=5)], None), [(1, 5)])
        self.assertEqual(SS.blur_windows([], None), [])
        self.assertEqual(SS.blur_windows([dict(type="scam", body="", s=1, e=3)], None), [])


if __name__ == "__main__":
    unittest.main()
