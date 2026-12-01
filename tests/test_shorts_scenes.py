"""Shorts v2 scenes: scheduler rules, scene events (timing, band, wrapping) and build_ass integration."""
import re
import unittest

from cybershorts import captions, recap_scenes as RS, shorts_scenes as SS

DEFAULTS = {"enabled": True, "scenes": ["scam", "stat", "flow", "cve", "terminal", "headline"], "scenes_max": 3,
            "min_scene_s": 2.5, "max_scene_s": 4.5, "footage_gap_s": 1.5, "max_cover": 0.5, "worry_meter": True,
            "worry_min_s": 3.5, "worry_max_s": 6.0, "scrim_opacity": 0.6, "caption_y": 0.77, "punch_in": True,
            "punch_scale": 1.08, "cut_max_s": 3.0, "scene_sfx": True}


class Cfg:
    def __init__(self, **v2):
        self.raw = {"shorts_v2": {**DEFAULTS, **v2}}

    def get(self, dotted, default=None):
        cur = self.raw
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur


COUNTS = [6, 10, 10, 10, 6]
STEP = 0.8
BEATS = [0.0, 4.8, 12.8, 20.8, 28.8]
DUR = 34.0
SCRIPT = "\n".join(" ".join(f"p{p + 1}w{j}" for j in range(n)) for p, n in enumerate(COUNTS))
WORDS = [(i * STEP, i * STEP + 0.3, tok) for i, tok in enumerate(SCRIPT.split())]
OT = {"hook_end": 2.5, "badge_end": 2.5, "card": None, "end_card": 28.8}
CARD = {"cve_id": "CVE-2025-12345", "cvss": 9.8, "severity": "Critical", "products": ["Acme VPN"],
        "exploited": True, "patch_available": True}


def tw(p, j):
    """Start time of word j of paragraph p (1-based)."""
    return (sum(COUNTS[:p - 1]) + j) * STEP


def scene(typ, para, j=1, **kw):
    cue = " ".join(f"p{para}w{j + k}" for k in range(3))
    base = {"type": typ, "para": para, "cue": cue}
    base.update({"stat": {"value": "10,000", "label": "reports"}, "headline": {"text": "Big news"},
                 "terminal": {"title": "t", "lines": [{"kind": "cmd", "text": "ls"}] * 3},
                 "scam": {"channel": "sms", "sender": "X", "body": "hi {link}", "flags": ["a"]},
                 "flow": {"title": "t", "nodes": [{"label": "a"}, {"label": "b"}], "arrows": [""]}}[typ])
    base.update(kw)
    return base


WORRY = {"level": 3, "label": "meh", "action": "Delete the text."}


def sched(v2, cfg=None, **kw):
    args = dict(words=WORDS, script=SCRIPT, beats=BEATS, duration=DUR, ot=OT, card=None)
    args.update(kw)
    return SS.schedule(cfg or Cfg(), v2, **args)


class ScheduleRules(unittest.TestCase):
    def test_pure_defaults_meter_window(self):
        r = sched({"worry": WORRY})
        self.assertEqual(r["worry"]["s"], 20.95)
        self.assertEqual(r["worry"]["e"], 26.95)   # s + worry_max_s
        self.assertEqual((r["worry"]["level"], r["worry"]["action"]), (3, "Delete the text."))

    def test_fewer_than_three_beats_schedules_nothing(self):
        r = sched({"worry": WORRY, "scenes": [scene("stat", 2)]}, beats=[0.0, 5.0], ot={"end_card": 5.0})
        self.assertEqual((r["scenes"], r["worry"]), ([], None))

    def test_hook_block(self):
        sc = [scene("stat", 2)]
        self.assertEqual(len(sched({"scenes": sc})["scenes"]), 1)
        late_hook = dict(OT, hook_end=6.0)      # blocked until 6.3 s
        self.assertEqual(sched({"scenes": sc}, ot=late_hook)["scenes"], [])

    def test_end_card_block(self):
        sc = [scene("stat", 3), scene("stat", 4, 6)]
        r = sched({"scenes": sc}, ot=dict(OT, end_card=26.0))
        self.assertEqual([x["para"] for x in r["scenes"]], [3])

    def test_footage_gap(self):
        a = scene("headline", 2, 1)                     # 5.6-0.15 .. +2.5
        near = scene("stat", 2, 3)                      # starts about 0.8 s after a ends
        far = scene("stat", 3, 3)
        r = sched({"scenes": [a, near]})
        self.assertEqual(len(r["scenes"]), 1)
        r = sched({"scenes": [a, far]})
        self.assertEqual(len(r["scenes"]), 2)
        s0, s1 = r["scenes"]
        self.assertGreaterEqual(s1["s"] - s0["e"], 1.5)

    def test_max_cover(self):
        v2 = {"worry": WORRY, "scenes": [scene("scam", 2)]}
        self.assertEqual(len(sched(v2)["scenes"]), 1)
        r = sched(v2, Cfg(max_cover=0.2))             # 6.8 s of cover, meter already uses 6.0
        self.assertIsNotNone(r["worry"])
        self.assertEqual(r["scenes"], [])

    def test_scenes_max_and_meter_excluded(self):
        sc = [scene("stat", 2), scene("stat", 3), scene("stat", 4)]
        self.assertEqual(len(sched({"scenes": sc}, Cfg(scenes_max=1))["scenes"]), 1)
        r = sched({"scenes": sc, "worry": WORRY}, Cfg(scenes_max=0))
        self.assertEqual(r["scenes"], [])
        self.assertIsNotNone(r["worry"])

    def test_scene_types_filter(self):
        r = sched({"scenes": [scene("stat", 2), scene("flow", 3)]}, Cfg(scenes=["flow"]))
        self.assertEqual([x["type"] for x in r["scenes"]], ["flow"])

    def test_meter_too_short_dropped(self):
        r = sched({"worry": WORRY}, beats=[0.0, 4.8, 12.8, 20.8, 23.5], ot=dict(OT, end_card=23.5))
        self.assertIsNone(r["worry"])          # 23.45 - 20.95 = 2.5 s < worry_min_s
        self.assertIsNone(sched({"worry": WORRY}, Cfg(worry_meter=False))["worry"])

    def test_meter_inside_blocked_window_dropped(self):
        self.assertIsNone(sched({"worry": WORRY}, ot=dict(OT, end_card=20.5))["worry"])

    def test_cue_time_anchor_and_fallback(self):
        r = sched({"scenes": [scene("stat", 3, 4)]})
        self.assertAlmostEqual(r["scenes"][0]["s"], round(tw(3, 4) - 0.15, 2))
        for words in ([], WORDS[:-1]):          # no words / words that don't line up with the script
            r = sched({"scenes": [scene("stat", 3, 4)]}, words=words)
            self.assertAlmostEqual(r["scenes"][0]["s"], round(BEATS[2] + 0.25, 2))

    def test_scene_length_by_type_and_window_shift(self):
        r = sched({"scenes": [scene("stat", 2, 1)]})
        self.assertAlmostEqual(r["scenes"][0]["e"] - r["scenes"][0]["s"], 3.0)
        # cue at the very end of paragraph 3: the scene is shifted back to keep its length
        r = sched({"scenes": [scene("scam", 3, cue="p3w8 p3w9")]})
        s = r["scenes"][0]
        self.assertAlmostEqual(s["e"], BEATS[3])
        self.assertAlmostEqual(s["e"] - s["s"], 4.5)

    def test_bad_para_skipped(self):
        for para in (1, 5, 9, True, "2"):
            self.assertEqual(sched({"scenes": [dict(scene("stat", 2), para=para)]})["scenes"], [])

    def test_meter_never_overlaps_classic_card(self):
        beats = [0.0, 4.0, 12.0]
        ot = dict(OT, card=(4.0, 8.5), end_card=12.0)
        r = sched({"worry": WORRY}, Cfg(scenes=[]), beats=beats, ot=ot, card=None, duration=14.0)
        self.assertIsNone(r["worry"])             # meter would start 4.15, inside the card window
        r = sched({"worry": WORRY}, beats=beats, ot=ot, card=CARD, duration=14.0)   # converted to a cve scene
        self.assertEqual([x["type"] for x in r["scenes"]], ["cve"])
        w = r["worry"]
        if w:
            self.assertFalse(w["s"] < r["scenes"][0]["e"] and r["scenes"][0]["s"] < w["e"])

    def test_cve_replaces_card(self):
        ot = dict(OT, card=(4.8, 9.3))
        r = sched({}, ot=ot, card=CARD)
        self.assertEqual([(x["type"], x["s"], x["e"]) for x in r["scenes"]], [("cve", 4.8, 9.3)])
        self.assertEqual(r["scenes"][0]["card"], CARD)
        # short card window is stretched to min_scene_s
        r = sched({}, ot=dict(OT, card=(4.8, 6.0)), card=CARD)
        self.assertAlmostEqual(r["scenes"][0]["e"] - r["scenes"][0]["s"], 2.5)
        # not allowed -> no cve scene, and the card window stays blocked for LLM scenes
        r = sched({"scenes": [scene("stat", 2, 1)]}, Cfg(scenes=["stat"]), ot=ot, card=CARD)
        self.assertEqual(r["scenes"], [])
        r = sched({"scenes": [scene("stat", 2, 1)]}, ot=ot, card=CARD)     # cve took the window
        self.assertEqual([x["type"] for x in r["scenes"]], ["cve"])

    def test_cuts_split_and_scene_starts(self):
        r = sched({})
        self.assertEqual(r["cuts"], [2.4, 7.47, 10.13, 15.47, 18.13, 23.47, 26.13])
        r = sched({"scenes": [scene("stat", 3, 2)]})
        st = r["scenes"][0]["s"]
        self.assertIn(st, r["cuts"])
        self.assertEqual(r["cuts"], sorted(r["cuts"]))
        # a scene starting <1 s after a beat start adds no cut
        r = sched({"scenes": [scene("stat", 2, 1)]})
        self.assertNotIn(r["scenes"][0]["s"], r["cuts"])

    def test_cuts_without_end_card_cover_tail(self):
        r = sched({}, ot=dict(OT, end_card=None))
        self.assertTrue(any(c > BEATS[-1] for c in r["cuts"]))

    def test_punch_in_false(self):
        r = sched({"scenes": [scene("stat", 3, 2)], "worry": WORRY}, Cfg(punch_in=False))
        self.assertEqual(r["cuts"], [])
        self.assertEqual(len(r["scenes"]), 1)

    def test_never_raises(self):
        r = SS.schedule(Cfg(), None, words=None, script=None, beats=None, duration=0, ot=None)
        self.assertEqual(r, {"scenes": [], "worry": None, "cuts": []})


# ------------------------------------------------------------------ event geometry
DIAL = re.compile(r"Dialogue: (\d+),(\d+:\d\d:\d\d\.\d\d),(\d+:\d\d:\d\d\.\d\d),(\w+),,0,0,0,,(.*)", re.S)
NUM = r"(-?\d+(?:\.\d+)?)"


def secs(t):
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def y_span(body):
    """(y0, y1, x0, x1) estimate for an event, or None."""
    m = re.match(r"\{([^{}]*)\}", body)
    tags = m.group(1)
    st = re.sub(r"\\t\([^()]*(?:\([^()]*\)[^()]*)*\)", "", tags)
    an = int((re.search(r"\\an(\d)", st) or [0, 7])[1])
    mv = re.search(r"\\move\(" + NUM + "," + NUM + "," + NUM + "," + NUM, st)
    pos = re.search(r"\\pos\(" + NUM + "," + NUM + r"\)", st)
    xs = [float(mv[1]), float(mv[3])] if mv else [float(pos[1])]
    ys = [float(mv[2]), float(mv[4])] if mv else [float(pos[2])]
    if "\\p1" in tags:
        nums = [float(v) for v in re.findall(NUM, body[body.index("}") + 1:].split("{")[0])]
        w, h = max(nums[0::2]), max(nums[1::2])
        if an == 5:
            return min(ys) - h / 2, max(ys) + h / 2, min(xs) - w / 2, max(xs) + w / 2
        return min(ys), max(ys) + h, min(xs), max(xs) + w
    fs = int(re.search(r"\\fs(\d+)", st)[1])
    n = body.count("\\N") + 1
    hh = n * fs * 1.17
    if an in (7, 8, 9):
        return min(ys), max(ys) + hh, 0, 0
    if an in (1, 2, 3):
        return min(ys) - hh, max(ys), 0, 0
    return min(ys) - hh / 2, max(ys) + hh / 2, 0, 0


def all_scenes():
    return [
        dict(scene("scam", 2), s=3.0, e=7.5, sender="Toll Services", flags=["Urgent deadline", "Tiny amount", "Strange link"],
             body="Final notice: you owe $4.15 in unpaid tolls. Pay today to avoid a $50 late fee: {link}"),
        dict(scene("scam", 2), s=8.0, e=12.0, channel="email", subject="Your parcel is held " * 3,
             sender="Parcel Service Delivery Team Notifications", body="x " * 60, flags=["A very long red flag text", "b", "c"]),
        dict(scene("stat", 2), s=13.0, e=16.0, value="$2.3 million", label="stolen from small businesses in one single year",
             context="reported to the authorities across the whole country"),
        dict(scene("flow", 3), s=17.0, e=21.5, title="How the very long attack chain works",
             nodes=[{"label": "Phishing email", "sub": "fake invoice"}, {"label": "Macro runs"},
                    {"label": "Credentials stolen", "sub": "sent to a server"}, {"label": "Ransom"}],
             arrows=["opens", "silently", "then"], fixed_in="3.2.1"),
        dict(scene("flow", 3), s=22.0, e=26.0, title="Two", nodes=[{"label": "a"}, {"label": "b"}], arrows=[""]),
        dict(scene("terminal", 3), s=27.0, e=31.0, title="Check version",
             lines=[{"kind": "cmd", "text": "acme --version"}, {"kind": "out", "text": "Acme VPN 3.1.0"},
                    {"kind": "alert", "text": "VULNERABLE: update now please"}] * 2),
        dict(scene("headline", 3), s=32.0, e=34.5, text="Hackers hit 40 hospitals overnight and stole every record"),
        {"type": "cve", "card": CARD, "s": 35.0, "e": 39.0},
    ]


WM = {"level": 4, "label": "A very long label about why this matters to you today", "action":
      "Update the app today and turn on automatic updates so you stay protected", "s": 40.0, "e": 46.0}


class SceneEvents(unittest.TestCase):
    def setUp(self):
        self.cfg = Cfg()
        self.scenes = all_scenes()
        self.under, self.over = SS.events(self.scenes, WM, self.cfg, 1080, 1920)
        self.lines = self.under + self.over

    def test_no_newlines_and_parse(self):
        self.assertTrue(self.lines)
        for l in self.lines:
            self.assertNotIn("\n", l)
            self.assertTrue(DIAL.match(l), l)

    def test_times_inside_windows(self):
        wins = [(x["s"], x["e"]) for x in self.scenes] + [(WM["s"], WM["e"])]
        for l in self.lines:
            m = DIAL.match(l)
            a, b = secs(m[2]), secs(m[3])
            self.assertTrue(any(s - 0.01 <= a and b <= e + 0.01 for s, e in wins), l[:120])

    def test_each_item_has_a_scrim(self):
        scrims = self.under
        self.assertEqual(len(scrims), len(self.scenes) + 1)
        self.assertIn("\\1a&H66&", scrims[0])        # opacity 0.6 -> alpha 0x66
        for l in scrims:
            self.assertEqual(DIAL.match(l)[1], "0")   # layer 0, below captions/handle/title
            self.assertIn("m 0 210 l", l)               # leaves the watermark logo undimmed
        for l in self.over:
            self.assertNotEqual(DIAL.match(l)[1], "0")

    def test_inside_band(self):
        for l in self.lines:
            m = DIAL.match(l)
            if m[1] == "0":
                continue
            y0, y1, *_ = y_span(m[5])
            self.assertGreaterEqual(y0, 280 - 8, l[:140])
            self.assertLessEqual(y1, 1300 + 8, l[:140])

    def test_inside_width_and_no_wrap(self):
        for l in self.lines:
            m = DIAL.match(l)
            if m[1] == "0" or "\\p1" in m[5]:
                continue
            fs = int(re.search(r"\\fs(\d+)", m[5])[1])
            mono = "Mono" in m[5]
            for ln in re.sub(r"\{[^{}]*\}", "", m[5]).split("\\N"):
                self.assertLessEqual(RS.est_w(ln, fs, 0.602 if mono else 0.62), 920, ln)

    def test_worry_without_action_omits_card(self):
        lines = sum(SS.events([], dict(WM, action=""), self.cfg, 1080, 1920), [])
        self.assertFalse(any("DO THIS" in l for l in lines))
        self.assertTrue(any("SHOULD YOU WORRY?" in l for l in lines))

    def test_meter_level_colours_and_stagger(self):
        for lvl, col in ((1, "&H58D130&"), (3, "&H00A5FF&"), (5, "&H303BFF&")):
            lines = SS.worry_meter({"level": lvl, "label": "x", "action": "y"}, 0, 6, RS.theme(None))
            blocks = [l for l in lines if "\\pos(" in l and ",540)" not in l and "\\1c" + col in l and "\\p1" in l]
            self.assertEqual(len(blocks), lvl)
            self.assertIn(f"{lvl}/5", "".join(lines))
        times = [DIAL.match(l)[2] for l in SS.worry_meter({"level": 5, "label": "", "action": ""}, 0, 6, RS.theme(None))
                 if "\\fscx115" in l]
        self.assertEqual(times, ["0:00:00.00", "0:00:00.15", "0:00:00.30", "0:00:00.45", "0:00:00.60"])

    def test_bad_level_returns_nothing(self):
        self.assertEqual(SS.worry_meter({"level": "x"}, 0, 6, RS.theme(None)), [])

    def test_chip_row_shrinks_then_drops(self):
        flags, fs, _ = SS._chip_row(["URGENT DEADLINE", "TINY AMOUNT", "STRANGE LINK"])
        self.assertEqual(len(flags), 3)
        self.assertLess(fs, 40)
        flags, fs, widths = SS._chip_row(["A" * 21, "B" * 21, "C" * 21])
        self.assertLess(len(flags), 3)
        self.assertLessEqual(sum(widths) + 20 * (len(flags) - 1), 960)

    def test_recap_builders_unchanged_signature(self):
        self.assertEqual(set(SS.VBUILDERS), {"scam", "flow", "stat", "terminal", "cve", "headline"})
        for k, b in SS.BOXES.items():
            self.assertLessEqual(b.y2, 1300)
            self.assertGreaterEqual(b.y, 280)


class AssIntegration(unittest.TestCase):
    def build(self, **kw):
        cfg = Cfg()
        chunks = captions.chunk_words(WORDS, 3)
        return captions.build_ass(chunks, cfg, "Fake toll texts", "@me", DUR, words=WORDS, keywords=["p2w3"],
                                  beats=BEATS, badge="SCAM", hook_text="Fake toll texts are back", **kw)

    def test_none_is_identical(self):
        self.assertEqual(self.build(), self.build(scenes=None, worry=None))
        self.assertEqual(self.build(), self.build(scenes=[], worry={}))
        self.assertNotIn("Style: Default", self.build())

    def test_v2_adds_style_and_events(self):
        ass = self.build(scenes=[dict(all_scenes()[2], s=13.0, e=16.0)], worry=dict(WM, s=20.95, e=26.0))
        self.assertIn("Style: Default,", ass)
        self.assertIn("SHOULD YOU WORRY?", ass)
        self.assertTrue(ass.endswith("\n"))
        self.assertNotIn("\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n\n", ass)

    def test_caption_y_moves_down(self):
        ass = self.build(worry=dict(WM, s=20.95, e=26.0))
        ys = []
        for l in ass.splitlines():
            m = DIAL.match(l)
            if m and m[4] == "Caption" and m[1] == "1":
                ys.append(int(re.search(r"\\pos\(\d+,(\d+)\)", m[5])[1]))
        self.assertTrue(ys)
        self.assertGreaterEqual(min(ys), 1340)
        base = self.build()
        self.assertIn(f"\\pos(540,{int(1920 * 0.6)})", base)

    def test_title_hidden_during_scenes(self):
        ass = self.build(scenes=[dict(all_scenes()[2], s=13.0, e=16.0)], worry=dict(WM, s=20.95, e=26.0))
        titles = [(secs(DIAL.match(l)[2]), secs(DIAL.match(l)[3])) for l in ass.splitlines()
                  if DIAL.match(l) and DIAL.match(l)[4] == "Title"]
        self.assertEqual(len(titles), 3)
        for a, b in titles:
            self.assertFalse(a < 16.0 and b > 13.0)
            self.assertFalse(a < 26.0 and b > 20.95)
        plain = [l for l in self.build().splitlines() if ",Title," in l]
        self.assertEqual(len(plain), 1)

    def test_scrim_before_other_events_and_overlays_after(self):
        ass = self.build(scenes=[dict(all_scenes()[2], s=13.0, e=16.0)], worry=dict(WM, s=20.95, e=26.0))
        evs = [l for l in ass.split("[Events]\n", 1)[1].splitlines() if l.startswith("Dialogue:")]
        scrims = [i for i, l in enumerate(evs) if DIAL.match(l)[1] == "0" and "\\p1" in l and "m 0 210" in l]
        self.assertEqual(scrims, [0, 1])
        for i, l in enumerate(evs):
            if i not in scrims and DIAL.match(l)[4] in ("Title", "Handle", "Caption", "Hook"):
                self.assertGreater(i, 1)
        self.assertLess(max(scrims), min(i for i, l in enumerate(evs) if "SHOULD YOU WORRY?" in l))

    def test_short_title_segments_dropped(self):
        # a scene ending 1.0 s after the hook leaves a <2 s sliver of title before it; it must not flicker
        ass = self.build(scenes=[dict(all_scenes()[2], s=4.0, e=7.0)])
        for l in ass.splitlines():
            m = DIAL.match(l)
            if m and m[4] == "Title":
                self.assertGreaterEqual(secs(m[3]) - secs(m[2]), 2.0)

    def test_write_ass_passthrough(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "x.ass"
            captions.write_ass(captions.chunk_words(WORDS, 3), Cfg(), "T", "@me", DUR, out, words=WORDS, beats=BEATS,
                               worry=dict(WM, s=20.95, e=26.0))
            self.assertIn("SHOULD YOU WORRY?", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
