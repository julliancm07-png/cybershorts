import copy
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from cybershorts import config, lab_captions as C

TS = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")


def mkcfg(**lab):
    raw = copy.deepcopy(config.DEFAULTS)
    raw["lab"] = {"whisper_model": "", "whisper_prompt": "Proxmox, nmap", "language": "en", **lab}
    return config.Config(Path(tempfile.mkdtemp()), raw, {})


def seg(start, text, wps=2.5, gap_after=0.0):
    toks = text.split()
    words, t = [], start
    for tok in toks:
        words.append({"start": t, "end": t + 1 / wps - 0.02, "word": tok})
        t += 1 / wps
    return {"start": start, "end": t, "text": text, "words": words}


def talk(n_segments=60, words_each=14):
    segs, t = [], 0.0
    for i in range(n_segments):
        text = " ".join(f"word{i}x{j}" + ("." if j == words_each - 1 else "") for j in range(words_each))
        s = seg(t, text)
        segs.append(s)
        t = s["end"] + (0.1 if i % 3 else 1.5)
    return segs


class FormatTests(unittest.TestCase):
    def test_srt_time(self):
        self.assertEqual(C.srt_time(0), "00:00:00,000")
        self.assertEqual(C.srt_time(3661.0075), "01:01:01,008")
        self.assertEqual(C.srt_time(59.9996), "00:01:00,000")
        self.assertEqual(C.srt_time(-4), "00:00:00,000")

    def test_wrap_lines(self):
        self.assertEqual(C.wrap_lines("short text"), ["short text"])
        self.assertEqual(C.wrap_lines(""), [])
        two = C.wrap_lines("the quick brown fox jumps over the lazy dog again and again today")
        self.assertEqual(len(two), 2)
        self.assertTrue(all(len(x) <= 42 for x in two))
        self.assertLess(abs(len(two[0]) - len(two[1])), 15)   # balanced
        self.assertGreater(len(C.wrap_lines("word " * 40)), 2)  # does not fit: caller sees > max_lines
        long = C.wrap_lines("x" * 100)
        self.assertTrue(all(len(x) <= 42 for x in long))

    def test_format_srt(self):
        s = C.format_srt([(0.0, 1.5, "Hello\nthere"), (2.0, 3.0, ""), (4.0, 5.25, "Bye")])
        self.assertEqual(s, "1\n00:00:00,000 --> 00:00:01,500\nHello\nthere\n\n2\n00:00:04,000 --> 00:00:05,250\nBye\n")
        self.assertEqual(C.format_srt([]), "")


class CueTests(unittest.TestCase):
    def check(self, cues, **kw):
        max_chars, max_lines = kw.get("max_chars", 42), kw.get("max_lines", 2)
        prev_end = -1
        for a, b, text in cues:
            lines = text.split("\n")
            self.assertLessEqual(len(lines), max_lines, text)
            for ln in lines:
                self.assertLessEqual(len(ln), max_chars, ln)
                self.assertTrue(ln.strip())
            self.assertLessEqual(b - a, kw.get("max_dur", 7.0) + 1e-9, text)
            self.assertGreaterEqual(b - a, kw.get("min_dur", 0.8) - 1e-9, text)
            self.assertGreaterEqual(a, prev_end - 1e-9)
            prev_end = b

    def test_limits_on_dense_talk(self):
        cues = C.build_cues(talk())
        self.assertGreater(len(cues), 30)
        self.check(cues)

    def test_all_text_preserved_in_order(self):
        segs = talk(10)
        cues = C.build_cues(segs)
        got = " ".join(c[2].replace("\n", " ") for c in cues).split()
        want = " ".join(s["text"] for s in segs).split()
        self.assertEqual(got, want)

    def test_max_dur_splits_slow_speech(self):
        slow = seg(0.0, "one two three four five six seven eight nine ten eleven twelve", wps=0.8)
        cues = C.build_cues([slow])
        self.assertGreater(len(cues), 1)
        self.check(cues)

    def test_pause_splits_cue(self):
        a, b = seg(0.0, "first part here"), seg(10.0, "second part here")
        cues = C.build_cues([a, b])
        self.assertEqual(len(cues), 2)
        self.assertLess(cues[0][1], 3.0)      # does not hang through the pause

    def test_short_cue_extended_into_gap(self):
        cues = C.build_cues([seg(0.0, "Yes.", wps=6), seg(5.0, "Next one here please")])
        self.assertGreaterEqual(cues[0][1] - cues[0][0], 0.8 - 1e-9)
        self.assertLessEqual(cues[0][1], cues[1][0])

    def test_short_cue_merged_when_neighbour_is_close(self):
        cues = C.build_cues([seg(0.0, "OK.", wps=6), seg(1.0, "Now we continue with the demo", wps=3)])
        self.check(cues)

    def test_offset_applied(self):
        base = C.build_cues([seg(1.0, "hello world there")])
        shifted = C.build_cues([seg(1.0, "hello world there")], offset=3.0)
        self.assertAlmostEqual(shifted[0][0], base[0][0] + 3.0)
        self.assertAlmostEqual(shifted[0][1], base[0][1] + 3.0)

    def test_segment_without_word_timing(self):
        cues = C.build_cues([{"start": 2.0, "end": 6.0, "text": "no word timing for this segment at all", "words": []}])
        self.assertEqual(len(cues), 1)
        self.assertAlmostEqual(cues[0][0], 2.0)
        self.check(cues)

    def test_tuple_words_and_overlong_word(self):
        s = {"start": 0.0, "end": 3.0, "text": "x", "words": [(0.0, 3.0, "https://" + "a" * 80)]}
        cues = C.build_cues([s])
        self.check(cues, max_lines=2)  # a 88 char token is hard-split into 2 lines of <=42... plus remainder
        self.assertEqual(C.build_cues([]), [])

    def test_custom_limits(self):
        cues = C.build_cues(talk(12), max_chars=20, max_lines=1, max_dur=3.0, min_dur=0.5)
        self.check(cues, max_chars=20, max_lines=1, max_dur=3.0, min_dur=0.5)

    def test_srt_output_is_well_formed(self):
        srt = C.format_srt(C.build_cues(talk(20), offset=3.0))
        blocks = srt.strip().split("\n\n")
        self.assertGreater(len(blocks), 10)
        last_end = -1.0
        for i, blk in enumerate(blocks, 1):
            lines = blk.split("\n")
            self.assertEqual(lines[0], str(i))
            self.assertRegex(lines[1], TS)
            self.assertLessEqual(len(lines) - 2, 2)
            a, b = lines[1].split(" --> ")
            self.assertGreaterEqual(_secs(a), last_end - 1e-3)
            last_end = _secs(b)
            self.assertGreaterEqual(_secs(b) - _secs(a), 0.8 - 1e-3)


def _secs(t):
    h, m, rest = t.split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        C._MODEL_CACHE.clear()

    def fake_model(self, segments):
        m = mock.Mock()
        m.transcribe.return_value = (iter(segments), NS(language="en"))
        return m

    def test_transcribe_maps_segments_and_passes_options(self):
        W = lambda s, e, w: NS(start=s, end=e, word=w)  # noqa: E731
        segs = [
            NS(start=0.0, end=2.0, text=" Hello Proxmox ", no_speech_prob=0.01, avg_logprob=-0.2,
               words=[W(0.0, 0.5, " Hello"), W(0.6, 1.5, " Proxmox"), W(1.5, 1.6, " ")]),
            NS(start=2.0, end=3.0, text="   ", no_speech_prob=0.0, avg_logprob=0.0, words=[]),
            NS(start=3.0, end=5.0, text="Thanks for watching", no_speech_prob=0.95, avg_logprob=-1.7, words=[]),
            NS(start=5.0, end=6.0, text="nmap scan", no_speech_prob=0.1, avg_logprob=-0.3, words=None),
        ]
        model = self.fake_model(segs)
        with mock.patch.object(C, "_model", return_value=model):
            out = C.transcribe(mkcfg(), "/w/cut.wav")
        self.assertEqual([s["text"] for s in out], ["Hello Proxmox", "nmap scan"])
        self.assertEqual(out[0]["words"], [{"start": 0.0, "end": 0.5, "word": "Hello"},
                                           {"start": 0.6, "end": 1.5, "word": "Proxmox"}])
        self.assertEqual(out[1]["words"], [])
        kw = model.transcribe.call_args.kwargs
        self.assertEqual(model.transcribe.call_args.args, ("/w/cut.wav",))
        self.assertTrue(kw["word_timestamps"])
        self.assertTrue(kw["vad_filter"])
        self.assertEqual(kw["initial_prompt"], "Proxmox, nmap")
        self.assertEqual(kw["language"], "en")
        self.assertFalse(kw["condition_on_previous_text"])

    def test_empty_prompt_and_language_become_none(self):
        model = self.fake_model([])
        with mock.patch.object(C, "_model", return_value=model):
            self.assertEqual(C.transcribe(mkcfg(whisper_prompt="", language=""), "/w.wav"), [])
        kw = model.transcribe.call_args.kwargs
        self.assertIsNone(kw["initial_prompt"])
        self.assertIsNone(kw["language"])

    def test_model_name_and_cache(self):
        self.assertEqual(C.model_name(mkcfg()), "base.en")
        self.assertEqual(C.model_name(mkcfg(whisper_model="small.en")), "small.en")
        fake_mod = mock.Mock()
        with mock.patch.dict("sys.modules", {"faster_whisper": fake_mod}):
            cfg = mkcfg()
            a = C._model(cfg)
            b = C._model(cfg)
        self.assertIs(a, b)
        fake_mod.WhisperModel.assert_called_once()
        kw = fake_mod.WhisperModel.call_args.kwargs
        self.assertEqual((kw["device"], kw["compute_type"], kw["cpu_threads"]), ("cpu", "int8", 2))
        self.assertEqual(fake_mod.WhisperModel.call_args.args, ("base.en",))


if __name__ == "__main__":
    unittest.main()
