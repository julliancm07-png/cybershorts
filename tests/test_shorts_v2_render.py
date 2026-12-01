"""Shorts v2: render cuts/punch-in and scene_starts SFX."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cybershorts import config, render, sound

HAVE_FF = shutil.which("ffmpeg") and shutil.which("ffprobe")


def mk_cfg(raw=None):
    return config.Config(Path(tempfile.mkdtemp()), raw or {}, {})


def capture_argv(cfg, tmp, **kw):
    calls = []

    def run(cmd, *a, **k):
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, "10.0\n", "")
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    clip = Path(tmp) / "c.mp4"
    clip.write_bytes(b"x")
    ass = Path(tmp) / "a.ass"
    ass.write_text("x")
    with mock.patch("cybershorts.render.subprocess.run", run):
        render.render(cfg, Path(tmp) / "a.wav", ass, [clip, clip], Path(tmp) / "o.mp4",
                      beats=[0, 4.0], watermark=False, **kw)
    return calls[0]


def fgraph(argv):
    return argv[argv.index("-filter_complex") + 1]


class RenderCuts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = mk_cfg()

    def test_none_and_empty_identical(self):
        a = capture_argv(self.cfg, self.tmp)
        self.assertEqual(a, capture_argv(self.cfg, self.tmp, cuts=None, punch_scale=1.0))
        self.assertEqual(a, capture_argv(self.cfg, self.tmp, cuts=[]))
        self.assertNotIn("split=", fgraph(a))

    def test_cuts_filter(self):
        # total 10.6; segs 4.0 and 6.6; cuts at 2.0 (seg0), 6.5 and 9.0 (seg1); 0.1/4.2 ignored/edge
        argv = capture_argv(self.cfg, self.tmp, cuts=[0.1, 2.0, 4.2, 6.5, 9.0, 99.0], punch_scale=1.08)
        g = fgraph(argv)
        self.assertEqual(g.count("split="), 2)
        self.assertIn("split=2", g)
        self.assertIn("split=3", g)
        self.assertEqual(len(re.findall(r"trim=start=", g)), 5)
        self.assertIn("concat=n=5:v=1:a=0[bg]", g)
        widths = re.findall(r"scale=(\d+):\d+:force_original", g)
        self.assertEqual(widths, ["1210", "1306", "1210", "1306", "1210"])
        xs = re.findall(r"x='min\(max\([\d.]+\+(-?)[\d.]+\*\(t/", g)
        self.assertEqual(xs, ["", "-", "", "-", ""])

    def test_durations_sum(self):
        argv = capture_argv(self.cfg, self.tmp, cuts=[2.0, 6.5, 9.0], punch_scale=1.08)
        g = fgraph(argv)
        durs = [float(x) for x in re.findall(r"trim=duration=([\d.]+)", g)]
        self.assertEqual(len(durs), 5)
        self.assertAlmostEqual(sum(durs[:2]), 4.0, places=2)
        self.assertAlmostEqual(sum(durs[2:]), 6.6, places=2)

    def test_edge_cuts_ignored(self):
        g = fgraph(capture_argv(self.cfg, self.tmp, cuts=[0.3, 3.7, 4.2, 10.4], punch_scale=1.08))
        self.assertNotIn("split=", g)
        self.assertIn("concat=n=2", g)

    def test_no_broll_unaffected(self):
        calls = []
        ass = Path(self.tmp) / "a.ass"
        ass.write_text("x")

        def run(cmd, *a, **k):
            if cmd[0] == "ffprobe":
                return subprocess.CompletedProcess(cmd, 0, "10.0\n", "")
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch("cybershorts.render.subprocess.run", run):
            render.render(self.cfg, "a.wav", ass, None, Path(self.tmp) / "o.mp4", watermark=False)
            render.render(self.cfg, "a.wav", ass, None, Path(self.tmp) / "o.mp4", watermark=False,
                          cuts=[2.0], punch_scale=1.08)
        self.assertEqual(calls[0], calls[1])


class RenderBlur(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = mk_cfg()

    def test_none_and_empty_identical(self):
        for kw in ({}, {"cuts": [2.0, 6.5], "punch_scale": 1.08}):
            a = capture_argv(self.cfg, self.tmp, **kw)
            self.assertEqual(a, capture_argv(self.cfg, self.tmp, blur_windows=None, **kw))
            self.assertEqual(a, capture_argv(self.cfg, self.tmp, blur_windows=[], **kw))
            self.assertNotIn("gblur", fgraph(a))

    def test_windows_graph(self):
        g = fgraph(capture_argv(self.cfg, self.tmp, blur_windows=[(3.0, 7.5), (8.0, 9.0)], cuts=[2.0]))
        self.assertEqual(g.count("gblur@sb=sigma"), 1)
        self.assertIn("between(t,3.000,7.500)+between(t,8.000,9.000)", g)
        self.assertIn("[bg]sendcmd=c='3.000 gblur@sb sigma 0.30,gblur@sb sigmaV 0.30;", g)
        # both axes must be driven by every command (gblur reads sigmaV only at init)
        self.assertEqual(g.count("gblur@sb sigmaV"), g.count(" gblur@sb sigma ") )
        self.assertTrue(g.endswith("[bgb];[bgb]format=yuv420p,ass=a.ass[v];[2:a]apad=pad_dur=0.6[a]") or
                        "[bgb]format=yuv420p,ass=" in g)
        times = [float(t) for t in re.findall(r"(\d+\.\d{3}) gblur@sb sigma", g)]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), len(set(times)))
        sig = [float(x) for x in re.findall(r"sigma (\d+\.\d+)", g)]
        self.assertTrue(all(0.3 <= x <= 14.0 for x in sig))
        self.assertEqual(max(sig), 14.0)

    def test_clamp_merge_cap(self):
        g = fgraph(capture_argv(self.cfg, self.tmp, blur_windows=[(-5, 2), (1.5, 4), (9, 99)]))
        self.assertIn("between(t,0.000,4.000)+between(t,9.000,10.600)", g)
        many = [(i * 1.5, i * 1.5 + 1.0) for i in range(8)]
        g = fgraph(capture_argv(self.cfg, self.tmp, blur_windows=many))
        self.assertEqual(g.count("between("), 6)

    def test_watermark_uses_bgb(self):
        logo = Path(self.tmp) / "logo.png"
        logo.write_bytes(b"x")
        with mock.patch("cybershorts.render._watermark_path", lambda cfg: logo), \
                mock.patch("cybershorts.render._logo_ok", lambda p: True):
            calls = []

            def run(cmd, *a, **k):
                if cmd[0] == "ffprobe":
                    return subprocess.CompletedProcess(cmd, 0, "10.0\n", "")
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            clip = Path(self.tmp) / "c.mp4"
            clip.write_bytes(b"x")
            ass = Path(self.tmp) / "a.ass"
            ass.write_text("x")
            with mock.patch("cybershorts.render.subprocess.run", run):
                render.render(self.cfg, "a.wav", ass, [clip], Path(self.tmp) / "o.mp4",
                              blur_windows=[(3, 6)])
        g = fgraph(calls[0])
        self.assertIn("[bgb][wm]overlay", g)
        self.assertNotIn("[bg][wm]", g)

    def test_config_sigma_ramp(self):
        cfg = mk_cfg({"shorts_v2": {"blur_sigma": 20, "blur_ramp_s": 0.2}})
        g = fgraph(capture_argv(cfg, self.tmp, blur_windows=[(3.0, 7.0)]))
        self.assertIn("sigma 20.00", g)
        self.assertEqual(len(re.findall(r"\d gblur@sb sigma ", g)), 14)  # n=6: 7 in + 7 out
        self.assertEqual(len(re.findall(r"\d gblur@sb sigma \d+\.\d+,gblur@sb sigmaV ", g)), 14)

    def test_ramp_spans_window_exactly(self):
        g = fgraph(capture_argv(self.cfg, self.tmp, blur_windows=[(3.0, 7.5)]))
        times = [float(x) for x in re.findall(r"(\d+\.\d{3}) gblur@sb sigma", g)]
        self.assertEqual(times[0], 3.0)
        self.assertEqual(times[-1], 7.5)
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(3.0 <= x <= 7.5 for x in times))
        # the in-ramp reaches full sigma at s + ramp, the out-ramp starts at e - ramp
        full = [x for x, sg in zip(times, re.findall(r"sigma (\d+\.\d+),", g)) if float(sg) == 14.0]
        self.assertAlmostEqual(min(full), 3.35, places=2)
        self.assertAlmostEqual(max(full), 7.15, places=2)

    def test_bad_config_falls_back(self):
        base = fgraph(capture_argv(self.cfg, self.tmp, blur_windows=[(3.0, 7.0)]))
        for sg, rp in (("abc", "x"), (None, None), (float("nan"), float("nan"))):
            cfg = mk_cfg({"shorts_v2": {"blur_sigma": sg, "blur_ramp_s": rp}})
            self.assertEqual(fgraph(capture_argv(cfg, self.tmp, blur_windows=[(3.0, 7.0)])), base)

    def test_config_clamped(self):
        cfg = mk_cfg({"shorts_v2": {"blur_sigma": 500, "blur_ramp_s": 9}})
        g = fgraph(capture_argv(cfg, self.tmp, blur_windows=[(3.0, 7.0)]))
        self.assertEqual(max(float(x) for x in re.findall(r"sigma (\d+\.\d+)", g)), 40.0)
        self.assertIn("4.000 gblur@sb", g)  # ramp clamped to 1.0 s -> full sigma at 3 + 1
        cfg = mk_cfg({"shorts_v2": {"blur_sigma": -3, "blur_ramp_s": 0}})
        g = fgraph(capture_argv(cfg, self.tmp, blur_windows=[(3.0, 7.0)]))
        self.assertEqual(max(float(x) for x in re.findall(r"sigma (\d+\.\d+)", g)), 1.0)
        self.assertIn("3.100 gblur@sb sigma 1.00", g)  # ramp floor 0.1 s

    def test_no_broll_ignores_windows(self):
        ass = Path(self.tmp) / "a.ass"
        ass.write_text("x")
        calls = []

        def run(cmd, *a, **k):
            if cmd[0] == "ffprobe":
                return subprocess.CompletedProcess(cmd, 0, "10.0\n", "")
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch("cybershorts.render.subprocess.run", run):
            render.render(self.cfg, "a.wav", ass, None, Path(self.tmp) / "o.mp4", watermark=False)
            render.render(self.cfg, "a.wav", ass, None, Path(self.tmp) / "o.mp4", watermark=False,
                          blur_windows=[(3, 6)])
        self.assertEqual(calls[0], calls[1])


class SceneSfx(unittest.TestCase):
    def setUp(self):
        self.cfg = mk_cfg()
        p = mock.patch.object(sound, "kit_file", lambda cfg, name: Path(f"/k/{name}.wav"))
        p.start()
        self.addCleanup(p.stop)

    def ev(self, **kw):
        return sound.short_events(self.cfg, [0, 5.0], 12.0, title="T", **kw)

    def test_none_unchanged(self):
        base = self.ev()
        self.assertEqual(base, self.ev(scene_starts=None))
        self.assertEqual(base, self.ev(scene_starts=[]))

    def test_added(self):
        base = self.ev()
        got = self.ev(scene_starts=[2.0, 8.0])
        self.assertIn((8.0, "card"), got)
        self.assertGreater(len(got), len(base))
        self.assertTrue(set(base) - set(got) <= set())  # nothing displaced here

    def test_flag_off_and_gap(self):
        self.cfg.raw.setdefault("shorts_v2", {})["scene_sfx"] = False
        self.assertEqual(self.ev(), self.ev(scene_starts=[8.0]))
        self.cfg.raw["shorts_v2"]["scene_sfx"] = True
        got = self.ev(scene_starts=[8.0, 8.05])
        self.assertEqual(sum(1 for t, n in got if n == "card" and 8.0 <= t < 8.1), 1)


@unittest.skipUnless(HAVE_FF, "ffmpeg missing")
class RealRender(unittest.TestCase):
    def test_real(self):
        tmp = Path(tempfile.mkdtemp())

        def ff(*a):
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *a], check=True)
        clips = []
        for i, src in enumerate(["testsrc2", "smptebars"]):
            c = tmp / f"c{i}.mp4"
            ff("-f", "lavfi", "-i", f"{src}=s=1080x1920:r=30:d=12", "-pix_fmt", "yuv420p", str(c))
            clips.append(c)
        wav = tmp / "a.wav"
        ff("-f", "lavfi", "-i", "sine=f=440:d=12", str(wav))
        ass = tmp / "a.ass"
        ass.write_text("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
                       "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                       "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
                       "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, "
                       "Encoding\nStyle: Default,Arial,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,"
                       "100,100,0,0,1,2,0,2,10,10,10,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
                       "MarginL, MarginR, MarginV, Effect, Text\n")
        out = tmp / "o.mp4"
        cuts = [2.5, 5.0, 7.5, 10.0]
        render.render(mk_cfg(), wav, ass, clips, out, beats=[0, 6.0], watermark=False,
                      cuts=cuts, punch_scale=1.08)
        self.assertAlmostEqual(render.probe_duration(out), 12.0 + render.PAD_SECONDS, delta=0.1)
        fr = Path("/tmp/t4frames")
        fr.mkdir(exist_ok=True)
        for n, t in (("a", 2.4), ("b", 2.6)):
            ff("-ss", str(t), "-i", str(out), "-frames:v", "1", str(fr / f"{n}.png"))


@unittest.skipUnless(HAVE_FF, "ffmpeg missing")
class RealBlur(unittest.TestCase):
    def test_real_blur_differs_mid_window(self):
        tmp = Path(tempfile.mkdtemp())

        def ff(*a):
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *a], check=True)
        clip = tmp / "c.mp4"
        ff("-f", "lavfi", "-i", "color=c=black:s=540x960:r=30:d=8,drawbox=x=170:y=380:w=200:h=200:color=white:t=fill", "-pix_fmt", "yuv420p", str(clip))
        wav = tmp / "a.wav"
        ff("-f", "lavfi", "-i", "sine=f=440:d=8", str(wav))
        ass = tmp / "a.ass"
        ass.write_text("[Script Info]\nScriptType: v4.00+\nPlayResX: 540\nPlayResY: 960\n\n"
                       "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, Alignment\n"
                       "Style: Default,Arial,40,&H00FFFFFF,2\n\n[Events]\nFormat: Layer, Start, End, "
                       "Style, Text\n")
        outs = {}
        for name, bw in (("p", None), ("b", [(2.0, 6.0)])):
            outs[name] = tmp / f"{name}.mp4"
            render.render(mk_cfg(), wav, ass, [clip], outs[name], watermark=False, blur_windows=bw)
        self.assertAlmostEqual(render.probe_duration(outs["b"]), 8.0 + render.PAD_SECONDS, delta=0.1)

        def frame(n, t):
            return subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(t), "-i", str(outs[n]),
                                   "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                  capture_output=True).stdout
        self.assertNotEqual(frame("p", 4.0), frame("b", 4.0))
        self.assertEqual(frame("p", 0.5)[:2000], frame("b", 0.5)[:2000])

        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy missing")

        def sharp(n, t):  # steepest step along x (vertical edges) and along y (horizontal edges)
            a = np.frombuffer(frame(n, t), np.uint8).reshape(1920, 1080).astype(float)
            return np.abs(np.diff(a, axis=1)).max(), np.abs(np.diff(a, axis=0)).max()
        px, py = sharp("p", 4.0)
        bx, by = sharp("b", 4.0)
        self.assertGreater(min(px, py), 100)  # hard white box edges in both directions
        self.assertLess(bx, 0.25 * px)  # horizontal blur
        self.assertLess(by, 0.25 * py)  # vertical blur: sigmaV must follow sigma
        mx, my = sharp("b", 2.15)  # mid-ramp: both axes partly blurred
        self.assertLess(mx, px)
        self.assertLess(my, py)
        self.assertGreater(my, by)


if __name__ == "__main__":
    unittest.main()
