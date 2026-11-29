"""Growth v1 captions/sound: hook_text card, CTA end card, new goldens, geometry, SFX alignment."""
import os
import re
import tempfile
import unittest
from pathlib import Path

FIX = Path(__file__).parent / "fixtures" / "shorts_ass"
CTA = "Follow so you hear about the next one before your bank texts you."
PROMISE = "Cyber news that actually affects you, in under a minute."
HOOK = "Your iPhone needs this update now"
BEATS = [0.0, 1.5, 3.0]


def _t(s):
    h, m, rest = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import captions, sound
        from cybershorts.config import load
        self.c, self.sound = captions, sound
        self.cfg = load()
        self.words = [(i * 0.5, (i + 1) * 0.5, f"w{i}") for i in range(9)]
        self.chunks = captions.chunk_words(self.words, 3)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def ass(self, dur=5.0, **kw):
        return self.c.build_ass(self.chunks, self.cfg, "Big VPN flaw", "@me", dur, words=self.words,
                                keywords=["VPN"], **kw)


class Goldens(Base):
    def cases(self):
        return {
            "growth_hook_only": lambda: self.ass(5.0, beats=BEATS, hook_text=HOOK),
            "growth_full": lambda: self.ass(8.0, beats=[0.0, 1.5, 3.0], badge="DAILY CYBER BRIEF #4",
                                            badge_color="#FF3B30", hook_text=HOOK, cta=CTA, promise=PROMISE),
        }

    def test_golden(self):
        regen = os.environ.get("REGEN_GOLDEN") == "1"
        for name, fn in self.cases().items():
            with self.subTest(case=name):
                got = fn()
                path = FIX / f"{name}.ass"
                if regen:
                    path.write_text(got, encoding="utf-8", newline="")
                self.assertEqual(got, path.read_bytes().decode("utf-8"))

    def test_none_kwargs_identical_to_old(self):
        for kw in ({}, {"beats": BEATS}):
            self.assertEqual(self.ass(5.0, **kw),
                             self.ass(5.0, hook_text=None, cta=None, promise=None, **kw))

    def test_switch_off_ignores_hook_text(self):
        self.cfg.raw.setdefault("captions", {})["hook_text"] = False
        self.assertEqual(self.ass(5.0, beats=BEATS, hook_text=HOOK), self.ass(5.0, beats=BEATS))

    def test_hook_text_replaces_title_in_hook_event(self):
        ass = self.ass(5.0, beats=BEATS, hook_text=HOOK)
        hook = [l for l in ass.splitlines() if ",Hook," in l]
        self.assertEqual(len(hook), 1)
        self.assertIn("IPHONE", hook[0])
        self.assertNotIn("VPN", hook[0])
        self.assertAlmostEqual(_t(hook[0].split(",")[2]), 2.5, places=2)
        title = [l for l in ass.splitlines() if ",Title," in l]
        self.assertAlmostEqual(_t(title[0].split(",")[1]), 2.5, places=2)

    def test_cta_card_text(self):
        ass = self.ass(8.0, beats=BEATS, cta=CTA, promise=PROMISE)
        self.assertNotIn("FOLLOW\\N", ass)
        self.assertIn("Follow", ass)
        flat = re.sub(r"\{[^}]*\}", "", ass.replace("\\N", " "))
        self.assertIn("so you hear about", flat)
        self.assertIn("@me", flat)
        self.assertIn("in under a minute", flat)

    def test_cta_extends_end_card_window(self):
        # tail 6.0 s: old rule (4.5) shows no end card; with a CTA it does
        self.assertNotIn("Follow", self.ass(9.0, beats=[0.0, 1.5, 3.0]))
        self.assertIn("Follow", self.ass(9.0, beats=[0.0, 1.5, 3.0], cta=CTA))
        self.assertNotIn("Follow", self.ass(11.0, beats=[0.0, 1.5, 3.0], cta=CTA))


class OverlayTimes(Base):
    def test_defaults_unchanged(self):
        ot = self.c.overlay_times(self.cfg, 7.0, title="T", beats=[0, 2, 4, 6], badge="B")
        self.assertAlmostEqual(ot["hook_end"], 1.6)
        self.assertAlmostEqual(ot["badge_end"], 1.6)

    def test_hook_text_times(self):
        ot = self.c.overlay_times(self.cfg, 7.0, title="T", beats=[0, 2, 4, 6], badge="B", hook_text=HOOK)
        self.assertAlmostEqual(ot["hook_end"], 2.5)
        self.assertGreaterEqual(ot["badge_end"], ot["hook_end"])

    def test_hook_text_without_title(self):
        ot = self.c.overlay_times(self.cfg, 7.0, title="", beats=None, hook_text=HOOK)
        self.assertAlmostEqual(ot["hook_end"], 2.5)

    def test_cta_tail(self):
        kw = dict(title="T", beats=[0, 2, 4, 6.0])
        self.assertIsNone(self.c.overlay_times(self.cfg, 12.0, **kw)["end_card"])
        self.assertIsNone(self.c.overlay_times(self.cfg, 13.5, cta=CTA, **kw)["end_card"])
        self.assertEqual(self.c.overlay_times(self.cfg, 12.9, cta=CTA, **kw)["end_card"], 6.0)
        self.cfg.raw.setdefault("branding", {})["end_card_cta_max_seconds"] = 3.0
        self.assertIsNone(self.c.overlay_times(self.cfg, 10.0, cta=CTA, **kw)["end_card"])


class Geometry(Base):
    W, H, SIZE = 1080, 1920, 92

    def test_hook_layout_bounds(self):
        texts = [HOOK, "Scam texts now fake your bank's fraud team", "Hackers", "A " * 3 + "B",
                 "Millions of Android phones get hit by one text"]
        for text in texts:
            for badge in (False, True):
                with self.subTest(text=text, badge=badge):
                    fs, lines, cy = self.c._hook_layout(self.W, self.H, text, self.SIZE, has_badge=badge)
                    self.assertGreaterEqual(fs, int(self.SIZE * 0.75))
                    self.assertLessEqual(fs, int(self.SIZE * 1.15))
                    half = len(lines) * fs * 1.2 / 2
                    cap_top = self.H * 0.6 - self.SIZE * 1.25
                    self.assertLessEqual(cy + half, cap_top - 120 + 1)
                    for ln in lines[:-1] if len(lines) > 3 else lines:
                        self.assertLessEqual(self.c._est_width(ln, fs, 0.68), self.W - 220 + 1)

    def test_font_steps_down_and_three_lines(self):
        fs, lines, _ = self.c._hook_layout(self.W, self.H, HOOK, self.SIZE)
        self.assertLessEqual(len(lines), 3)
        fs2, lines2, _ = self.c._hook_layout(self.W, self.H, "Scam texts now fake your bank's fraud team",
                                             self.SIZE)
        self.assertLessEqual(len(lines2), 3)
        fs3, _lines3, _ = self.c._hook_layout(self.W, self.H, "Update now", self.SIZE)
        self.assertLessEqual(max(fs, fs2), fs3)  # longer text never gets a bigger font than a short one

    def _events(self, ass):
        pos = lambda l: tuple(int(x) for x in re.search(r"\\pos\((\d+),(\d+)\)", l).groups())  # noqa: E731
        hook = [l for l in ass.splitlines() if ",Hook," in l][0]
        pill = [l for l in ass.splitlines() if "\\p1" in l and "\\fad(120,200)" in l][0]
        return hook, pill, pos

    def test_badge_hook_geometry(self):
        for text in (HOOK, "Scam texts now fake your bank's fraud team", "Update now"):
            for badge in ("BREAKING", "DAILY CYBER BRIEF #12", "A VERY LONG SERIES BADGE NAME #123"):
                with self.subTest(text=text, badge=badge):
                    ass = self.ass(8.0, beats=BEATS, badge=badge, badge_color="#FF3B30", hook_text=text)
                    hook, pill, pos = self._events(ass)
                    hx, hy = pos(hook)
                    fs = int(re.search(r"\\fs(\d+)", hook).group(1))
                    n_lines = hook.count("\\N") + 1
                    hook_top = hy - n_lines * fs * 1.2 / 2
                    hook_bottom = hy + n_lines * fs * 1.2 / 2
                    px, py = pos(pill)
                    drawing = pill.split("{\\p0}")[0]
                    # pill drawing: "m r 0 l w-r 0 ..." -> height is the biggest y in the path
                    nums = [int(n) for n in re.findall(r"-?\d+", drawing.split("}", 1)[1])]
                    pw, ph = max(nums[0::2]), max(nums[1::2])
                    self.assertLess(py + ph, hook_top)
                    self.assertGreaterEqual(py, int(self.H * 0.08))
                    self.assertLessEqual(pw, int(self.W * 0.9))
                    self.assertGreaterEqual(hx - 0, 110)
                    cap_top = self.H * 0.6 - self.SIZE * 1.25
                    self.assertLess(hook_bottom, cap_top - 120 + 1)

    def test_hook_x_within_margins(self):
        for text in (HOOK, "Scam texts now fake your bank's fraud team"):
            fs, lines, _cy = self.c._hook_layout(self.W, self.H, text, self.SIZE)
            for ln in lines:
                half = self.c._est_width(ln, fs, 0.68) / 2
                self.assertGreaterEqual(self.W / 2 - half, 110 - 1)
                self.assertLessEqual(self.W / 2 + half, self.W - 110 + 1)

    def test_end_card_promise_y(self):
        ass = self.ass(8.0, beats=BEATS, cta=CTA, promise=PROMISE)
        ys = [int(re.search(r"\\pos\(\d+,(\d+)\)", l).group(1)) for l in ass.splitlines()
              if "\\alpha&H40&" in l]
        self.assertEqual(len(ys), 1)
        self.assertLessEqual(ys[0], int(self.H * 0.72))

    def test_cta_block_clears_promise(self):
        ass = self.ass(8.0, beats=BEATS, cta=CTA, promise=PROMISE)
        ys = sorted(int(re.search(r"\\pos\(\d+,(\d+)\)", l).group(1)) for l in ass.splitlines()
                    if l.startswith("Dialogue: 2,0:00:03.00"))
        self.assertEqual(len(ys), 3)
        self.assertLess(ys[1] + 60, ys[2])


class SfxAlignment(Base):
    def setUp(self):
        super().setUp()
        kit = Path(self._tmp.name) / "kit"
        kit.mkdir()
        for n in ("hook", "whoosh", "breaking", "card", "outro"):
            (kit / f"{n}.mp3").write_bytes(b"x" * 10)
        self.cfg.raw.setdefault("sound", {})["folder"] = str(kit)

    def test_events_follow_overlay_times(self):
        beats = [0.0, 2.0, 4.0, 6.0]
        kw = dict(title="T", hook_text=HOOK, cta=CTA)
        ot = self.c.overlay_times(self.cfg, 12.5, beats=beats, **kw)
        evs = self.sound.short_events(self.cfg, beats, 12.5, **kw)
        names = {n: t for t, n in evs}
        self.assertEqual(names["outro"], ot["end_card"])
        self.assertIn("hook", names)
        # without cta the 6.5 s tail is too long for an end card: no outro
        evs2 = self.sound.short_events(self.cfg, beats, 12.5, title="T", hook_text=HOOK)
        self.assertNotIn("outro", {n for _t, n in evs2})
        self.assertIsNone(self.c.overlay_times(self.cfg, 12.5, beats=beats, title="T")["end_card"])

    def test_hook_text_only_still_gets_hook_sfx(self):
        evs = self.sound.short_events(self.cfg, None, 5.0, title="", hook_text=HOOK)
        self.assertEqual([n for _t, n in evs], ["hook"])

    def test_short_sfx_reads_overlay_keys(self):
        from unittest import mock
        seen = {}

        def fake(cfg, beats_, dur, **kw):
            seen.update(kw)
            return []
        with mock.patch.object(self.sound, "short_events", fake):
            self.sound.short_sfx(self.cfg, 1, "v.wav", beats=[0.0, 2.0], duration=5.0, title="T",
                                 overlay={"hook_text": HOOK, "cta": CTA})
        self.assertEqual(seen["hook_text"], HOOK)
        self.assertEqual(seen["cta"], CTA)


if __name__ == "__main__":
    unittest.main()
