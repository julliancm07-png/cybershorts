import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cybershorts import config, lab_edit as E

FIX = Path(__file__).parent / "fixtures" / "lab_ffmpeg"
LAB = {"fps": 30, "width": 1920, "height": 1080, "intro_seconds": 3, "outro_seconds": 12, "crf": 20,
       "preset": "veryfast", "max_silence": 1.2, "keep_silence": 0.35, "silence_db": -40, "static_only": True,
       "trim_silence": True, "denoise": True, "highpass_hz": 80, "audio_track": 0, "render_timeout": 600,
       "loudness": {"i": -16, "tp": -1.5, "lra": 11}}


def mkcfg(**lab):
    raw = copy.deepcopy(config.DEFAULTS)
    raw["lab"] = {**LAB, **lab}
    return config.Config(Path(tempfile.mkdtemp()), raw, {})


def fx(name):
    return (FIX / name).read_text(encoding="utf-8")


PROBE = E.Probe(duration=20.0, width=1440, height=900, fps=60.0, vcodec="h264", has_audio=True,
                a_index=1, a_start=0.0, v_start=0.0)


class ProbeTests(unittest.TestCase):
    def test_parse_probe_fixture(self):
        p = E.parse_probe(fx("probe.json"))
        self.assertEqual((p.width, p.height, p.fps, p.vcodec), (1440, 900, 60.0, "h264"))
        self.assertTrue(p.has_audio)
        self.assertEqual(p.a_index, 1)
        self.assertAlmostEqual(p.duration, 20.0)

    def test_audio_track_choice_and_fallback(self):
        d = {"format": {"duration": "10"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 10, "height": 10,
             "avg_frame_rate": "30000/1001", "start_time": "0.033"},
            {"index": 1, "codec_type": "audio", "start_time": "0.1"},
            {"index": 2, "codec_type": "audio", "start_time": "0.2"}]}
        p = E.parse_probe(d, 1)
        self.assertEqual((p.a_index, p.a_start, p.v_start), (2, 0.2, 0.033))
        self.assertAlmostEqual(p.fps, 29.97, places=2)
        self.assertEqual(E.parse_probe(d, 9).a_index, 1)

    def test_no_audio_and_no_video(self):
        d = {"format": {"duration": "5"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 4, "height": 4, "avg_frame_rate": "0/0",
             "r_frame_rate": "25/1"}]}
        p = E.parse_probe(json.dumps(d))
        self.assertFalse(p.has_audio)
        self.assertEqual(p.a_index, -1)
        self.assertEqual(p.fps, 25.0)
        with self.assertRaises(ValueError):
            E.parse_probe({"format": {}, "streams": [{"codec_type": "audio", "index": 0}]})

    def test_probe_runs_ffprobe(self):
        with mock.patch.object(E, "run_ff", return_value=fx("probe.json")) as r:
            p = E.probe("/x/a.mp4", mkcfg(audio_track=0))
        self.assertEqual(r.call_args.args[0][0], "ffprobe")
        self.assertEqual(p.vcodec, "h264")


class ParserTests(unittest.TestCase):
    def test_loudnorm(self):
        m = E.parse_loudnorm(fx("loudnorm.txt"))
        self.assertEqual(m, {"input_i": -32.15, "input_tp": -24.06, "input_lra": 4.7, "input_thresh": -42.29,
                             "target_offset": 0.08})

    def test_loudnorm_silent_input_is_clamped(self):
        m = E.parse_loudnorm(fx("loudnorm_silent.txt"))
        self.assertEqual(m["input_i"], -99.0)
        self.assertEqual(m["target_offset"], 99.0)

    def test_loudnorm_missing(self):
        with self.assertRaises(ValueError):
            E.parse_loudnorm("nothing here")
        with self.assertRaises(ValueError):
            E.parse_loudnorm('{ "input_i" : "-20" }')

    def test_silences_fixture(self):
        s = E.parse_silences(fx("silencedetect.txt"), 20.0)
        self.assertEqual([(round(a, 2), round(b, 2)) for a, b in s], [(3.05, 5.04), (8.04, 10.54), (13.03, 17.04)])

    def test_silences_edges_and_eof(self):
        s = E.parse_silences(fx("silencedetect_edges.txt"), 7.0)
        self.assertEqual(s[0][0], 0.0)
        self.assertAlmostEqual(s[-1][1], 7.0)
        # a start without an end runs to EOF; negative starts clamp to 0; end is capped to the duration
        self.assertEqual(E.parse_silences("[silencedetect @ 0x1] silence_start: -0.00133\n", 9.0), [(0.0, 9.0)])
        self.assertEqual(E.parse_silences("silence_start: 5\n", 9.0), [(5.0, 9.0)])
        self.assertEqual(E.parse_silences("silence_start: 1\nsilence_end: 99 | silence_duration: 98", 10.0), [(1.0, 10.0)])

    def test_freezes_fixture(self):
        self.assertEqual(E.parse_freezes(fx("freezedetect.txt"), 20.0), [(4.0, 9.0), (12.0, 17.0)])

    def test_freeze_without_end_runs_to_eof(self):
        self.assertEqual(E.parse_freezes(fx("freezedetect_eof.txt"), 6.0), [(2.0, 6.0)])

    def test_empty(self):
        self.assertEqual(E.parse_silences("", 5.0), [])
        self.assertEqual(E.parse_freezes("", 5.0), [])


class ArgvTests(unittest.TestCase):
    def test_measure(self):
        a = E.audio_measure_cmd(mkcfg(), "/s/in.mp4", PROBE)
        self.assertEqual(a[:6], ["ffmpeg", "-y", "-hide_banner", "-nostats", "-loglevel", "info"])
        self.assertEqual(a[a.index("-map") + 1], "0:1")
        self.assertEqual(a[a.index("-af") + 1],
                         "aformat=sample_rates=48000:channel_layouts=mono,highpass=f=80,afftdn=nr=12:nf=-50,"
                         "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json")
        self.assertEqual(a[-3:], ["-f", "null", "-"])

    def test_measure_without_denoise_or_highpass(self):
        a = E.audio_measure_cmd(mkcfg(denoise=False, highpass_hz=0), "/s/in.mp4", PROBE)
        af = a[a.index("-af") + 1]
        self.assertNotIn("afftdn", af)
        self.assertNotIn("highpass", af)

    def test_clean_second_pass(self):
        m = E.parse_loudnorm(fx("loudnorm.txt"))
        a = E.audio_clean_cmd(mkcfg(), "/s/in.mp4", PROBE, m, "/w/clean.wav")
        self.assertEqual(a, [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", "/s/in.mp4", "-map", "0:1", "-vn", "-sn",
            "-af", "asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0,"
                   "aformat=sample_rates=48000:channel_layouts=mono,highpass=f=80,"
                   "afftdn=nr=12:nf=-50,loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=-32.15:measured_TP=-24.06:"
                   "measured_LRA=4.7:measured_thresh=-42.29:offset=0.08:linear=true,aresample=48000,"
                   "apad=whole_dur=20.000",
            "-t", "20.000", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", "-threads", "2", "/w/clean.wav"])

    def test_clean_audio_offsets(self):
        late = E.Probe(20.0, 10, 10, 30, "h264", True, 1, 0.5, 0.0)
        early = E.Probe(20.0, 10, 10, 30, "h264", True, 1, 0.0, 0.25)
        def af(p):
            a = E.audio_clean_cmd(mkcfg(), "/s", p, None, "/o.wav")
            return a[a.index("-af") + 1]
        self.assertIn("adelay=500:all=1,aresample=48000:async=1:first_pts=0", af(late))
        self.assertIn("atrim=start=0.250,asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0", af(early))
        self.assertNotIn("measured_I", af(late))   # no measurement -> plain single pass

    def test_silence_and_freeze(self):
        s = E.silence_cmd(mkcfg(), "/w/c.wav")
        self.assertIn("silencedetect=noise=-40dB:d=1.2", s)
        f = E.freeze_cmd(mkcfg(), "/s/in.mp4")
        self.assertIn("freezedetect=n=-60dB:d=1", f[f.index("-vf") + 1])
        self.assertIn("fps=5", f[f.index("-vf") + 1])
        self.assertEqual(f[f.index("-map") + 1], "0:v:0")

    def test_audio_cut_uses_frame_sized_chunks_and_select(self):
        a = E.audio_cut_cmd(mkcfg(), "/w/c.wav", [(0.0, 1.0), (2.0, 3.0)], "/w/cut.wav")
        af = a[a.index("-af") + 1]
        self.assertTrue(af.startswith("asetnsamples=n=1600:p=1,aselect='gte(t,0.0000)*lt(t,0.9990)+gte(t,1.9990)*lt(t,2.9990)'"))
        self.assertTrue(af.endswith(",asetpts=N/48000/TB"))
        a60 = E.audio_cut_cmd(mkcfg(fps=60), "/w/c.wav", [(0, 1)], "/w/cut.wav")
        self.assertIn("asetnsamples=n=800", a60[a60.index("-af") + 1])

    def test_select_expr_many_ranges_stays_one_argument(self):
        rng = [(i * 2.0, i * 2.0 + 1.0) for i in range(500)]
        expr = E.select_expr(rng)
        self.assertEqual(expr.count("*lt("), 500)
        self.assertLess(len(expr), E.FFMPEG_ARG_MAX)
        with self.assertRaises(ValueError):
            E.select_expr([])
        with self.assertRaises(ValueError):
            E.audio_cut_cmd(mkcfg(), "/w", [(i * 2.0, i * 2.0 + 1.0) for i in range(5000)], "/o")

    def test_mix_silent_intro_and_outro(self):
        a = E.mix_cmd(mkcfg(), "/w/cut.wav", 3, 12, "/w/mix.wav")
        g = a[a.index("-filter_complex") + 1]
        self.assertEqual(g.count("anullsrc"), 0)  # silence comes from -i lavfi inputs
        self.assertEqual(a.count("lavfi"), 2)
        self.assertIn("[intro][main][outro]concat=n=3:v=0:a=1,alimiter=limit=0.95:level=disabled[a]", g)
        self.assertEqual(a[-1], "/w/mix.wav")
        self.assertIn("pcm_s16le", a)

    def test_mix_with_kit(self):
        a = E.mix_cmd(mkcfg(), "/w/cut.wav", 3, 12, "/w/mix.wav", theme="/k/theme.mp3", sting="/k/outro.mp3",
                      bed="/k/bed.mp3")
        g = a[a.index("-filter_complex") + 1]
        self.assertIn("volume=-12dB,atrim=0:3.000", g)           # theme level from sound.recap
        self.assertIn("volume=-14dB", g)                         # bed_db -22 + 8
        self.assertIn("volume=-10dB,atrim=0:12.000", g)          # sting gain
        self.assertIn("amix=inputs=2:duration=longest:normalize=0", g)
        self.assertEqual(a[a.index("-stream_loop") + 1], "-1")
        self.assertNotIn("lavfi", a)

    def test_mix_without_intro(self):
        a = E.mix_cmd(mkcfg(), "/w/cut.wav", 0, 0, "/w/mix.wav")
        g = a[a.index("-filter_complex") + 1]
        self.assertIn("[main]concat=n=1:v=0:a=1", g)

    def test_mix_snaps_to_frames(self):
        g = (lambda a: a[a.index("-filter_complex") + 1])(E.mix_cmd(mkcfg(), "/w/c.wav", 3.01, 12, "/o.wav", theme="/t.mp3"))
        self.assertIn("atrim=0:3.000", g)
        g = (lambda a: a[a.index("-filter_complex") + 1])(E.mix_cmd(mkcfg(), "/w/c.wav", 3.04, 12, "/o.wav", theme="/t.mp3"))
        self.assertIn("atrim=0:3.033", g)

    def test_final_cmd_snapshot(self):
        cfg = mkcfg()
        rng = [(0.0, 13.4), (16.6, 20.0)]
        a = E.final_cmd(cfg, "/s/in.mp4", PROBE, rng, "/w/i.png", "/w/i.ass", "/w/o.png", "/w/o.ass",
                        "/w/mix.wav", 23.8, "/v/final.mp4")
        self.assertEqual(a[:6], ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-framerate"])
        ins = [a[i + 1] for i, x in enumerate(a) if x == "-i"]
        self.assertEqual(ins, ["/w/i.png", "/s/in.mp4", "/w/o.png", "/w/mix.wav"])
        g = a[a.index("-filter_complex") + 1]
        self.assertEqual(g.count("concat=n=3:v=1:a=0"), 1)
        self.assertIn("[0:v]scale=1920:1080:flags=lanczos,setsar=1,format=yuv420p,loop=loop=-1:size=1:start=0,"
                      "trim=end_frame=90,setpts=N/30/TB,ass=filename=/w/i.ass[intro]", g)
        self.assertIn("trim=end_frame=360,setpts=N/30/TB,ass=filename=/w/o.ass[outro]", g)
        self.assertIn("[1:v:0]setpts=PTS-STARTPTS,fps=30,tpad=stop_mode=clone:stop=-1,"
                      "trim=end_frame=600,select='gte(t,0.0000)*lt(t,13.3990)+gte(t,16.5990)*lt(t,19.9990)',"
                      "setpts=N/30/TB,scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
                      "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p[main]", g)
        self.assertEqual(a.count("libx264"), 1)
        for k, v in (("-preset", "veryfast"), ("-crf", "20"), ("-g", "60"), ("-bf", "2"), ("-threads", "2"),
                     ("-filter_complex_threads", "2"), ("-movflags", "+faststart"), ("-map", "[v]"), ("-t", "23.800")):
            self.assertEqual(a[a.index(k) + 1], v, k)
        self.assertNotIn("-tune", a)
        self.assertEqual(a[a.index("-map", a.index("-map") + 1) + 1], "3:a:0")
        self.assertEqual(a[-1], str(E.tmp_output("/v/final.mp4")))
        self.assertEqual(a[-3:-1], ["-f", "mp4"])

    def test_final_cmd_escapes_filter_paths(self):
        g = E.final_cmd(mkcfg(), "/s", PROBE, [(0, 1)], "/i.png", "/w a,b/it's:x.ass", "/o.png", "/o.ass", "/m.wav", 16, "/f.mp4")
        g = g[g.index("-filter_complex") + 1]
        self.assertIn(r"ass=filename=/w a\,b/it\'s\\:x.ass[intro]", g)

    def test_tmp_output(self):
        self.assertEqual(E.tmp_output("/v/draft_1.mp4"), Path("/v/draft_1.tmp.mp4"))


class CutRangeTests(unittest.TestCase):
    def cut(self, sil, dur=20.0, freezes=None, **kw):
        kw.setdefault("max_silence", 1.2)
        kw.setdefault("keep", 0.35)
        return E.cut_ranges(sil, dur, fps=30, freezes=freezes, **kw)

    def assertGrid(self, ranges, fps=30):
        for a, b in ranges:
            self.assertAlmostEqual(a * fps, round(a * fps), places=6)
            self.assertAlmostEqual(b * fps, round(b * fps), places=6)

    def test_no_silence_keeps_everything(self):
        self.assertEqual(self.cut([]), [(0.0, 20.0)])

    def test_short_silence_is_kept(self):
        self.assertEqual(self.cut([(5.0, 6.2)]), [(0.0, 20.0)])

    def test_middle_silence_keeps_margin_each_side_and_snaps_inwards(self):
        r = self.cut([(5.0, 9.0)])
        self.assertEqual(len(r), 2)
        self.assertGrid(r)
        self.assertEqual(r[0][0], 0.0)
        self.assertAlmostEqual(r[1][1], 20.0)
        # cut region [5.35, 8.65] shrinks inwards: kept ends >= 5.35 and kept starts <= 8.65
        self.assertGreaterEqual(r[0][1], 5.35 - 1e-9)
        self.assertLessEqual(r[0][1], 5.35 + 1 / 30)
        self.assertLessEqual(r[1][0], 8.65 + 1e-9)
        self.assertGreaterEqual(r[1][0], 8.65 - 1 / 30)

    def test_leading_silence(self):
        r = self.cut([(0.0, 3.0)])
        self.assertEqual(len(r), 1)
        self.assertAlmostEqual(r[0][0], 2.65, delta=1 / 30)   # keeps 0.35 s before the speech
        self.assertLessEqual(r[0][0], 2.65 + 1e-9)
        self.assertAlmostEqual(r[0][1], 20.0)

    def test_trailing_silence(self):
        r = self.cut([(16.0, 20.0)])
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0][0], 0.0)
        self.assertAlmostEqual(r[0][1], 16.35, delta=1 / 30)
        self.assertGreaterEqual(r[0][1], 16.35 - 1e-9)

    def test_trailing_silence_to_eof_with_fractional_duration(self):
        r = E.cut_ranges([(5.0, 10.01)], 10.01, max_silence=1.2, keep=0.35, fps=30)
        self.assertEqual(len(r), 1)   # no sliver frame left after the cut
        self.assertEqual(r[0][0], 0.0)

    def test_back_to_back_silences_merge(self):
        r = self.cut([(5.0, 7.0), (7.0, 9.0)])
        # second one's margin sits at 7.0 - 0.35, inside the first cut: net result is one cut 5.35..8.65
        self.assertEqual(len(r), 2)
        self.assertGreater(r[1][0] - r[0][1], 3.0)

    def test_close_silences_leave_a_speech_island(self):
        r = self.cut([(2.0, 4.0), (4.3, 7.0)])
        self.assertEqual(len(r), 3)
        self.assertGrid(r)
        self.assertGreater(r[1][1] - r[1][0], 0.3)  # 0.3 s of non-silence + margins, never clipped

    def test_everything_silent(self):
        r = self.cut([(0.0, 20.0)])
        self.assertEqual(r, [])

    def test_freeze_intersection_only(self):
        # silence 2..8 but the picture is only still 4..7 -> cut 4.35..6.65 only
        r = self.cut([(2.0, 8.0)], freezes=[(4.0, 7.0)])
        self.assertEqual(len(r), 2)
        self.assertGreaterEqual(r[0][1], 4.35 - 1e-9)
        self.assertLessEqual(r[1][0], 6.65 + 1e-9)
        self.assertLess(r[0][1], 4.5)
        self.assertGreater(r[1][0], 6.5)

    def test_freeze_overlap_shorter_than_threshold_not_cut(self):
        self.assertEqual(self.cut([(2.0, 8.0)], freezes=[(7.0, 8.0)]), [(0.0, 20.0)])

    def test_freezes_empty_means_nothing_is_still(self):
        self.assertEqual(self.cut([(2.0, 8.0)], freezes=[]), [(0.0, 20.0)])

    def test_freeze_none_means_audio_only(self):
        self.assertEqual(len(self.cut([(2.0, 8.0)], freezes=None)), 2)

    def test_real_fixture_motion_silence_is_not_cut(self):
        sil = E.parse_silences(fx("silencedetect.txt"), 20.0)
        frz = E.parse_freezes(fx("freezedetect.txt"), 20.0)
        r = self.cut(sil, freezes=frz)
        self.assertEqual(len(r), 2)
        self.assertAlmostEqual(r[0][1], 13.4, delta=0.04)   # only the silence over the still window 12-17 is cut
        self.assertAlmostEqual(r[1][0], 16.63, delta=0.04)

    def test_fractional_duration_floors_to_frames(self):
        r = E.cut_ranges([], 10.02, max_silence=1.2, keep=0.35, fps=30)
        self.assertEqual(r, [(0.0, 10.0)])

    def test_zero_duration(self):
        self.assertEqual(E.cut_ranges([], 0.0, max_silence=1.2, keep=0.35, fps=30), [])

    def test_never_cuts_more_than_the_silence(self):
        sil = [(3.0, 5.5), (9.1, 14.9), (18.0, 20.0)]
        r = self.cut(sil)
        gaps = [(r[i][1], r[i + 1][0]) for i in range(len(r) - 1)]
        gaps = [(0.0, r[0][0])] * (r[0][0] > 0) + gaps + [(r[-1][1], 20.0)] * (r[-1][1] < 20.0 - 1e-9)
        self.assertEqual(len(gaps), 3)
        for g0, g1 in gaps:  # every removed stretch lies inside one silence
            self.assertTrue(any(a <= g0 + 1e-9 and g1 <= b + 1e-9 for a, b in sil), (g0, g1))
        self.assertGrid(r)


class PlanCutsTests(unittest.TestCase):
    SIL = [(2.0, 8.0)]

    def test_trim_off_keeps_whole_clip(self):
        r = E.plan_cuts(mkcfg(trim_silence=False), 20.0, self.SIL, [(2.0, 8.0)])
        self.assertEqual(r, [(0.0, 20.0)])

    def test_static_only_uses_freezes(self):
        r = E.plan_cuts(mkcfg(static_only=True), 20.0, self.SIL, [(4.0, 7.0)])
        self.assertEqual(len(r), 2)
        self.assertLess(r[0][1], 4.5)

    def test_static_only_without_freeze_data_cuts_nothing(self):
        self.assertEqual(E.plan_cuts(mkcfg(static_only=True), 20.0, self.SIL, None), [(0.0, 20.0)])

    def test_static_only_off_ignores_freezes(self):
        r = E.plan_cuts(mkcfg(static_only=False), 20.0, self.SIL, [])
        self.assertEqual(len(r), 2)
        self.assertGreater(r[1][0] - r[0][1], 5.0)


class TimeMapTests(unittest.TestCase):
    R = [(0.0, 5.0), (8.0, 12.0), (15.0, 20.0)]

    def test_duration_and_removed(self):
        tm = E.TimeMap(self.R)
        self.assertEqual(tm.duration, 14.0)
        self.assertEqual(tm.removed, 6.0)
        self.assertEqual(E.TimeMap(self.R, 22.0).removed, 8.0)
        self.assertEqual(E.TimeMap([]).duration, 0.0)

    def test_old_to_new(self):
        tm = E.TimeMap(self.R)
        self.assertEqual(tm.old_to_new(0.0), 0.0)
        self.assertEqual(tm.old_to_new(4.0), 4.0)
        self.assertEqual(tm.old_to_new(9.0), 6.0)
        self.assertEqual(tm.old_to_new(16.0), 10.0)
        self.assertEqual(tm.old_to_new(6.5), 5.0)    # inside a cut -> the cut point
        self.assertEqual(tm.old_to_new(13.0), 9.0)
        self.assertEqual(tm.old_to_new(99.0), 14.0)
        self.assertEqual(tm.old_to_new(-1.0), 0.0)

    def test_new_to_old(self):
        tm = E.TimeMap(self.R)
        self.assertEqual(tm.new_to_old(0.0), 0.0)
        self.assertEqual(tm.new_to_old(6.0), 9.0)
        self.assertEqual(tm.new_to_old(9.5), 15.5)
        self.assertEqual(tm.new_to_old(99.0), 20.0)
        self.assertEqual(tm.new_to_old(-3.0), 0.0)

    def test_round_trip_inside_kept_ranges(self):
        tm = E.TimeMap(self.R)
        for t in (0.0, 1.5, 4.99, 8.0, 10.25, 15.0, 19.9):
            self.assertAlmostEqual(tm.new_to_old(tm.old_to_new(t)), t, places=9)
        for t in (0.0, 3.0, 5.0, 6.0, 9.0, 13.9):
            self.assertAlmostEqual(tm.old_to_new(tm.new_to_old(t)), t, places=9)

    def test_map_of_cut_ranges_output(self):
        r = E.cut_ranges([(5.0, 9.0)], 20.0, max_silence=1.2, keep=0.35, fps=30)
        tm = E.TimeMap(r, 20.0)
        self.assertAlmostEqual(tm.duration + tm.removed, 20.0)
        self.assertAlmostEqual(tm.old_to_new(20.0), tm.duration)


class RunTests(unittest.TestCase):
    def test_run_ff_returns_stderr_or_stdout(self):
        ok = subprocess.CompletedProcess([], 0, stdout="out", stderr="err")
        with mock.patch.object(subprocess, "run", return_value=ok):
            self.assertEqual(E.run_ff(["ffmpeg"], timeout=5, what="x"), "out")
            self.assertEqual(E.run_ff(["ffmpeg"], timeout=5, what="x", stderr=True), "err")

    def test_run_ff_failures(self):
        bad = subprocess.CompletedProcess([], 1, stdout="", stderr="boom " * 1000)
        with mock.patch.object(subprocess, "run", return_value=bad):
            with self.assertRaises(RuntimeError) as c:
                E.run_ff(["ffmpeg"], timeout=5, what="cut")
        self.assertIn("cut failed (exit 1)", str(c.exception))
        self.assertLess(len(str(c.exception)), 1700)
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 5)):
            with self.assertRaisesRegex(RuntimeError, "timed out after 5s"):
                E.run_ff(["ffmpeg"], timeout=5, what="cut")
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(RuntimeError, "not found"):
                E.run_ff(["ffmpeg"], timeout=5, what="cut")

    def test_run_final_replaces_tmp_and_cleans_up(self):
        d = Path(tempfile.mkdtemp())
        out = d / "final.mp4"
        tmp = E.tmp_output(out)

        def fake(argv, **kw):
            tmp.write_bytes(b"x")
            return ""
        with mock.patch.object(E, "run_ff", side_effect=fake):
            self.assertEqual(E.run_final(mkcfg(), ["ffmpeg"], out), out)
        self.assertTrue(out.exists())
        self.assertFalse(tmp.exists())

    def test_run_final_failure_removes_tmp_and_keeps_old_output(self):
        d = Path(tempfile.mkdtemp())
        out = d / "final.mp4"
        out.write_bytes(b"old")
        tmp = E.tmp_output(out)

        def boom(argv, **kw):
            tmp.write_bytes(b"half")
            raise RuntimeError("ffmpeg final render failed")
        with mock.patch.object(E, "run_ff", side_effect=boom):
            with self.assertRaises(RuntimeError):
                E.run_final(mkcfg(), ["ffmpeg"], out)
        self.assertFalse(tmp.exists())
        self.assertEqual(out.read_bytes(), b"old")

    def test_kit_audio_off_when_sound_disabled(self):
        cfg = mkcfg()
        cfg.raw["sound"]["enabled"] = False
        self.assertEqual(E.kit_audio(cfg), {"theme": None, "sting": None, "bed": None})

    def test_kit_audio_finds_files(self):
        cfg = mkcfg()
        kit = cfg.path() / cfg.get("sound.folder", "brand/sound")
        kit.mkdir(parents=True)
        for n in ("theme.mp3", "outro.wav", "bed1.mp3"):
            (kit / n).write_bytes(b"x" * 10)
        k = E.kit_audio(cfg)
        self.assertEqual((k["theme"].name, k["sting"].name, k["bed"].name), ("theme.mp3", "outro.wav", "bed1.mp3"))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealFfmpegTests(unittest.TestCase):
    """A 9 s recording through the whole edit chain: durations, frame count and sync must match."""

    def sh(self, *a):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *a], check=True)

    def test_end_to_end(self):
        w = Path(tempfile.mkdtemp())
        cfg = mkcfg(intro_seconds=1, outro_seconds=1, width=320, height=180, static_only=False,
                    max_silence=0.8, keep_silence=0.2)
        self.sh("-f", "lavfi", "-i", "testsrc2=s=400x300:r=60:d=9", "-f", "lavfi", "-i",
                "sine=f=300:r=44100:d=9,volume='if(lt(t,2)+between(t,6,7),0.5,0)':eval=frame",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(w / "s.mp4"))
        self.sh("-f", "lavfi", "-i", "color=c=0x203040:s=320x180", "-frames:v", "1", str(w / "c.png"))
        ass = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n\n[V4+ Styles]\nFormat: Name, Fontname, "
               "Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
               "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, "
               "Encoding\nStyle: Default,DejaVu Sans,30,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,"
               "1,2,0,5,10,10,10,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, "
               "Text\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,CARD\n")
        (w / "c.ass").write_text(ass)
        src = w / "s.mp4"
        p = E.probe(src, cfg)
        m = E.parse_loudnorm(E.run_ff(E.audio_measure_cmd(cfg, src, p), timeout=120, what="m", stderr=True))
        E.run_ff(E.audio_clean_cmd(cfg, src, p, m, w / "clean.wav"), timeout=120, what="c")
        sil = E.parse_silences(E.run_ff(E.silence_cmd(cfg, w / "clean.wav"), timeout=120, what="s", stderr=True), p.duration)
        rng = E.plan_cuts(cfg, p.duration, sil, None)
        self.assertGreaterEqual(len(rng), 2)
        tm = E.TimeMap(rng, p.duration)
        self.assertLess(tm.duration, 7.0)
        E.run_ff(E.audio_cut_cmd(cfg, w / "clean.wav", rng, w / "cut.wav"), timeout=120, what="ac")
        i, o = E.edit_seconds(cfg)
        E.run_ff(E.mix_cmd(cfg, w / "cut.wav", i, o, w / "mix.wav"), timeout=120, what="mix")
        total = i + tm.duration + o
        out = w / "final.mp4"
        argv = E.final_cmd(cfg, src, p, rng, w / "c.png", w / "c.ass", w / "c.png", w / "c.ass", w / "mix.wav", total, out)
        E.run_final(cfg, argv, out)
        self.assertFalse(E.tmp_output(out).exists())
        info = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(out)],
            capture_output=True, text=True, check=True).stdout)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        a = next(s for s in info["streams"] if s["codec_type"] == "audio")
        self.assertEqual((v["width"], v["height"]), (320, 180))
        self.assertEqual(int(v["nb_read_frames"]), round(total * 30))
        self.assertAlmostEqual(float(info["format"]["duration"]), total, delta=0.05)
        self.assertAlmostEqual(float(a["duration"]), float(v["duration"]), delta=0.05)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class RealFfmpegSyncTests(unittest.TestCase):
    def sh(self, *a):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *a], check=True)

    def info(self, path):
        return json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True, text=True, check=True).stdout)

    def test_late_start_audio_keeps_video_as_long_as_audio(self):
        """Audio starting 0.7 s late makes the container longer than the video stream: the picture is
        held on its last frame so video and audio both end at intro + edited + outro."""
        w = Path(tempfile.mkdtemp())
        cfg = mkcfg(intro_seconds=1, outro_seconds=1, width=320, height=180, static_only=False, trim_silence=False)
        self.sh("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=6",
                "-itsoffset", "0.7", "-f", "lavfi", "-i", "sine=f=300:r=48000:d=6",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-map", "0:v", "-map", "1:a",
                str(w / "s.mkv"))
        self.sh("-f", "lavfi", "-i", "color=c=0x203040:s=320x180", "-frames:v", "1", str(w / "c.png"))
        (w / "c.ass").write_text("[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n\n[Events]\n"
                                 "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
        src = w / "s.mkv"
        p = E.probe(src, cfg)
        self.assertGreater(p.a_start, 0.5)   # the source really has late-start audio
        rng = E.plan_cuts(cfg, p.duration, [], None)
        E.run_ff(E.audio_clean_cmd(cfg, src, p, None, w / "clean.wav"), timeout=120, what="c")
        E.run_ff(E.audio_cut_cmd(cfg, w / "clean.wav", rng, w / "cut.wav"), timeout=120, what="ac")
        i, o = E.edit_seconds(cfg)
        E.run_ff(E.mix_cmd(cfg, w / "cut.wav", i, o, w / "mix.wav"), timeout=120, what="mix")
        edited = E.TimeMap(rng, p.duration).duration
        total = i + edited + o
        out = w / "final.mp4"
        E.run_final(cfg, E.final_cmd(cfg, src, p, rng, w / "c.png", w / "c.ass", w / "c.png", w / "c.ass",
                                     w / "mix.wav", total, out), out)
        info = self.info(out)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        a = next(s for s in info["streams"] if s["codec_type"] == "audio")
        self.assertLess
        self.assertAlmostEqual(float(v["duration"]), total, delta=1 / 30 + 1e-3)
        self.assertAlmostEqual(float(a["duration"]), total, delta=0.05)
        self.assertLessEqual(abs(int(v["nb_read_frames"]) - round(total * 30)), 1)

    def test_timestamp_gap_is_kept_as_silence(self):
        """A 2 s hole in the audio timestamps (mic dropout) must stay a 2 s hole, not collapse."""
        w = Path(tempfile.mkdtemp())
        cfg = mkcfg(denoise=False, highpass_hz=0)
        # tone 0-3 s, nothing 3-5 s, tone 5-8 s: the audio timestamps jump by 2 s after 3 s
        self.sh("-f", "lavfi", "-i", "testsrc2=s=64x64:r=10:d=8", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=6",
                "-map", "0:v", "-map", "1:a", "-af", "asetpts='if(gte(N/48000,3),PTS+2/TB,PTS)'",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "pcm_s16le", str(w / "ref.mkv"))
        src = w / "ref.mkv"
        p = E.probe(src, cfg)
        m = E.parse_loudnorm(E.run_ff(E.audio_measure_cmd(cfg, src, p), timeout=120, what="m", stderr=True))
        E.run_ff(E.audio_clean_cmd(cfg, src, p, m, w / "clean.wav"), timeout=120, what="c")
        err = E.run_ff(E.silence_cmd(mkcfg(silence_db=-40, max_silence=0.5), w / "clean.wav"), timeout=120,
                       what="s", stderr=True)
        gaps = E.parse_silences(err, p.duration)
        self.assertAlmostEqual(p.duration, 8.0, delta=0.1)
        self.assertEqual(len(gaps), 1, gaps)
        self.assertTrue(any(abs(a - 3.0) < 0.15 and abs(b - 5.0) < 0.15 for a, b in gaps), gaps)


if __name__ == "__main__":
    unittest.main()
