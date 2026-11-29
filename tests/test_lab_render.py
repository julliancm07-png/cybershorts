import copy
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cybershorts import config, lab_cards, lab_edit as E, lab_render as R


def mkcfg(**lab):
    raw = copy.deepcopy(config.DEFAULTS)
    raw["lab"].update(lab)
    return config.Config(Path(tempfile.mkdtemp()), raw, {})


PROBE = E.Probe(duration=20.0, width=1440, height=900, fps=60.0, vcodec="h264", has_audio=True,
                a_index=1, a_start=0.0, v_start=0.0)
LONG = "Scanning every host on my homelab network with nmap and then inspecting the packets in Wireshark"


def inside(box, w, h):
    x, y, bw, bh = box
    return x >= 0 and y >= 0 and x + bw <= w and y + bh <= h


class CardTests(unittest.TestCase):
    def test_intro_boxes_inside_frame_even_with_long_input(self):
        cfg = mkcfg()
        for title in (LONG, "Hi", "A" * 200, "Supercalifragilisticexpialidocious" * 4):
            ev, boxes = lab_cards.intro_layout(cfg, title, "Cyber Shorts Channel " * 3, "@" + "h" * 80, 3)
            self.assertTrue(ev)
            for b in boxes:
                self.assertTrue(inside(b, 1920, 1080), (title[:20], b))

    def test_outro_stays_in_top_40_percent(self):
        cfg = mkcfg()
        for line in ("", "Follow for daily cyber news.", "word " * 80):
            ev, boxes = lab_cards.outro_layout(cfg, "@yourhandle", 12, line)
            for b in boxes:
                self.assertTrue(inside(b, 1920, 1080))
                self.assertLess(b[1] + b[3], 0.4 * 1080, b)
        # the \pos y of every text event is above the line too
        ass = lab_cards.outro_ass(cfg, "@yourhandle", 12, "Follow for daily cyber news.")
        for y in re.findall(r"\\pos\([\d.]+,(\d+)\)", ass):
            self.assertLess(int(y), 0.4 * 1080)

    def test_thumbnail_text_right_half_below_logo(self):
        cfg = mkcfg()
        for text in ("port scan live demo", "wireshark", "this is far too long to be on a thumbnail ok"):
            ev, boxes = lab_cards.thumbnail_layout(cfg, text)
            for b in boxes:
                self.assertTrue(inside(b, 1280, 720), (text, b))
                self.assertGreaterEqual(b[0], 0.5 * 1280 - 1)
                self.assertGreaterEqual(b[1], 0.25 * 720)   # logo sits in the top-right corner

    def test_ass_has_header_and_playres(self):
        cfg = mkcfg()
        self.assertIn("PlayResX: 1920", lab_cards.intro_ass(cfg, "T", "C", "@h", 3))
        t = lab_cards.thumbnail_ass(cfg, "x", w=1280, h=720)
        self.assertIn("PlayResX: 1280", t)
        self.assertIn("PlayResY: 720", t)
        self.assertIn("LAB", t)

    def test_text_cannot_inject_ass_tags(self):
        ass = lab_cards.intro_ass(mkcfg(), "evil {\\pos(0,0)} title", "ch", "@h", 3)
        self.assertNotIn("{\\pos(0,0)}", ass)


class FinalTests(unittest.TestCase):
    def setUp(self):
        self.cfg = mkcfg()
        self.tmp = Path(tempfile.mkdtemp())
        self.cards = {k: self.tmp / f"{k}.x" for k in ("intro_png", "intro_ass", "outro_png", "outro_ass")}
        self.ranges = [(0.0, 5.0), (7.0, 20.0)]

    def run_final(self, **kw):
        seen = {}

        def fake(argv, **k):
            seen["argv"] = argv
            (self.tmp / "o.tmp.mp4").write_bytes(b"x")
            return ""
        with mock.patch.object(E, "run_ff", side_effect=fake):
            out = R.render_final(self.cfg, self.tmp / "src.mp4", PROBE, self.ranges, self.tmp / "a.wav",
                                 self.tmp / "o.mp4", cards=self.cards, **kw)
        return out, seen["argv"]

    def test_single_encode_select_concat_threads(self):
        out, argv = self.run_final()
        self.assertEqual(argv.count("libx264"), 1)
        fg = argv[argv.index("-filter_complex") + 1]
        self.assertIn("select=", fg)
        self.assertIn("concat=n=3", fg)
        i = argv.index("-threads")
        self.assertEqual(argv[i + 1], "2")
        self.assertTrue(out.exists())
        self.assertFalse((self.tmp / "o.tmp.mp4").exists())
        total = 3 + 18 + 12
        self.assertEqual(argv[argv.index("-t") + 1], f"{total:.3f}")

    def test_temp_removed_on_failure(self):
        def boom(argv, **k):
            (self.tmp / "o.tmp.mp4").write_bytes(b"partial")
            raise RuntimeError("ffmpeg final render failed")
        with mock.patch.object(E, "run_ff", side_effect=boom):
            with self.assertRaises(RuntimeError):
                R.render_final(self.cfg, self.tmp / "src.mp4", PROBE, self.ranges, self.tmp / "a.wav",
                               self.tmp / "o.mp4", cards=self.cards)
        self.assertFalse((self.tmp / "o.tmp.mp4").exists())
        self.assertFalse((self.tmp / "o.mp4").exists())

    def test_builds_and_removes_own_cards(self):
        made = []

        def fake_cards(cfg, work, prefix, title, **k):
            c = {}
            for key in ("intro_png", "intro_ass", "outro_png", "outro_ass"):
                p = Path(work) / f"{prefix}_{key}"
                p.write_text("x")
                c[key] = p
            made.extend(c.values())
            return c
        with mock.patch.object(R, "render_cards", side_effect=fake_cards):
            with mock.patch.object(E, "run_ff", side_effect=lambda a, **k: (self.tmp / "o.tmp.mp4").write_bytes(b"x")):
                R.render_final(self.cfg, "s.mp4", PROBE, self.ranges, "a.wav", self.tmp / "o.mp4",
                               title="T", work=self.tmp, prefix="lab_1")
        self.assertTrue(made)
        self.assertFalse(any(p.exists() for p in made))

    def test_requires_ranges_and_card_source(self):
        with self.assertRaises(ValueError):
            R.render_final(self.cfg, "s", PROBE, [], "a", self.tmp / "o.mp4", cards=self.cards)
        with self.assertRaises(ValueError):
            R.render_final(self.cfg, "s", PROBE, self.ranges, "a", self.tmp / "o.mp4")


class PreviewTests(unittest.TestCase):
    def test_plan_720_for_short_and_480_for_long(self):
        cfg = mkcfg()
        w, h, k = R.preview_plan(cfg, 8 * 60)
        self.assertEqual((w, h), (1280, 720))
        self.assertGreaterEqual(k, 450)
        w, h, k = R.preview_plan(cfg, 20 * 60)
        self.assertEqual((w, h), (854, 480))
        self.assertLess(k, 450)

    def test_cmd_has_fps_and_size(self):
        cfg = mkcfg()
        argv = R.preview_cmd(cfg, "a.mp4", "b.mp4", 1280, 720, 600)
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("fps=15", vf)
        self.assertIn("scale=1280:720", vf)
        self.assertEqual(argv[argv.index("-b:v") + 1], "600k")

    def test_retries_lower_when_oversize(self):
        cfg = mkcfg()
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "p.mp4"
        calls = []

        def fake(argv, **k):
            calls.append(argv[argv.index("-b:v") + 1])
            out.write_bytes(b"x" * (46 * 1024 * 1024 if len(calls) == 1 else 1000))
            return ""
        with mock.patch.object(E, "run_ff", side_effect=fake):
            R.render_preview(cfg, tmp / "a.mp4", out, 300)
        self.assertEqual(len(calls), 2)
        self.assertLess(int(calls[1][:-1]), int(calls[0][:-1]))


class ThumbnailTests(unittest.TestCase):
    def test_fallback_to_plain_background_when_still_fails(self):
        cfg = mkcfg()
        tmp = Path(tempfile.mkdtemp())
        calls = []

        def still(clip, out, **k):
            calls.append(clip)
            if clip is not None:
                raise RuntimeError("no frame")
            Path(out).write_bytes(b"png")
            return Path(out)

        def thumb(cfg, still_p, ass, out):
            Path(out).write_bytes(b"jpg")
            return Path(out)
        with mock.patch.object(R.recap_render, "extract_still", side_effect=still), \
                mock.patch.object(E, "run_ff", return_value=""), \
                mock.patch.object(R.recap_render, "render_thumbnail", side_effect=thumb):
            got = R.render_thumbnail(cfg, tmp / "f.mp4", 10.0, "port scan", tmp, tmp / "t.jpg")
        self.assertEqual(got, (tmp / "t.jpg").resolve() if got.is_absolute() else got)
        self.assertEqual(calls, [tmp / "f.mp4", None])
        self.assertFalse(list(tmp.glob("lab_thumb_*")))

    def test_none_when_everything_fails(self):
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(R.recap_render, "extract_still", side_effect=RuntimeError("x")):
            self.assertIsNone(R.render_thumbnail(mkcfg(), tmp / "f.mp4", 1, "t", tmp, tmp / "t.jpg"))

    def test_still_cmd_blurs_right_side(self):
        argv = R.thumb_still_cmd("a.png", "b.png")
        fg = argv[argv.index("-filter_complex") + 1]
        self.assertIn("boxblur", fg)
        self.assertIn("overlay", fg)


if __name__ == "__main__":
    unittest.main()
