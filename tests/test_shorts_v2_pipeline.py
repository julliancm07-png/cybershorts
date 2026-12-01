"""Shorts v2 pipeline wiring: draft creation, render_draft scheduling/fallback, cache, header (all offline)."""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_sound_regression import BASE_DATA, CASES, DURATION, _fake_run, _words

SCRIPT = "Your phone needs an update today.\n\nAttackers are using a flaw now.\n\nInstall the update."
V2 = {"v": 1, "worry": {"level": 4, "label": "Active attacks", "action": "Install the update"},
      "scenes": [{"type": "scam", "para": 2, "cue": "using a flaw"}, {"type": "stat", "para": 2, "cue": "flaw now"}]}
SCHED = {"scenes": [{"type": "scam", "s": 2.0, "e": 4.5}, {"type": "stat", "s": 4.6, "e": 5.4}],
         "worry": {"level": 4, "s": 5.0, "e": 5.9}, "cuts": [1.5, 3.0]}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        self.addCleanup(lambda: os.environ.pop("APP_DIR", None) if self._old is None
                        else os.environ.__setitem__("APP_DIR", self._old))
        from cybershorts import config, db, pipeline

        self.db, self.pipeline = db, pipeline
        self.cfg = config.load()
        self.cfg.telegram_bot_token, self.cfg.telegram_chat_id = "t", "1"
        self.conn = db.connect(self.cfg)
        db.init(self.conn)
        self.addCleanup(self.conn.close)


class RenderWiring(Base):
    def _draft(self, extra=None):
        wav = self.cfg.path("work") / "a.wav"
        wav.write_bytes(b"fake")
        data = {**BASE_DATA, **CASES["regular_beats"]["data"], **(extra or {})}
        return self.db.create_draft(self.conn, "http://x", "awaiting_review", json.dumps(data), audio_path=str(wav))

    def _render(self, did, *, sched=None, sched_exc=None, broll=False, render_fail_first=False):
        self.ass, self.rend, self.sfx = [], [], []
        tg = mock.Mock()
        tg.send_video.return_value = {"result": {"message_id": 7}}
        n = {"r": 0}

        def ass(*a, **k):
            self.ass.append(k)
            Path(a[5]).write_text("x")

        def rend(cfg, audio, assf, clips, out, **k):
            n["r"] += 1
            self.rend.append((clips, k))
            if render_fail_first and n["r"] <= int(render_fail_first):
                raise RuntimeError("boom")
            Path(out).write_bytes(b"fake")

        def sfx(cfg, did_, wav, **k):
            self.sfx.append(k)
            return None

        def fake_broll(cfg_, n_, q, prefix, **kw):
            ps = []
            for i in range(n_):
                p = Path(f"{prefix}_{i}.mp4")
                p.write_bytes(b"fake")
                ps.append(p)
            return ps

        sch = mock.Mock(side_effect=sched_exc) if sched_exc else mock.Mock(return_value=sched or SCHED)
        self.sch = sch
        with mock.patch("subprocess.run", side_effect=_fake_run([])), \
             mock.patch("cybershorts.captions.transcribe_words", return_value=_words()), \
             mock.patch("cybershorts.visuals.fetch_broll_set", side_effect=fake_broll if broll else (lambda *a, **k: [])), \
             mock.patch("cybershorts.captions.write_ass", side_effect=ass), \
             mock.patch("cybershorts.render.render", side_effect=rend), \
             mock.patch("cybershorts.sound.short_sfx", side_effect=sfx), \
             mock.patch("cybershorts.shorts_scenes.schedule", sch), \
             mock.patch("cybershorts.shorts_visuals.write_shorts_visuals") as llm, \
             mock.patch("cybershorts.pipeline._telegram", return_value=tg):
            self.llm = llm
            self.pipeline.render_draft(self.cfg, did)
        self.tg = tg

    def test_no_v2_data_is_plain(self):
        did = self._draft()
        self._render(did)
        self.sch.assert_not_called()
        self.assertNotIn("scenes", self.ass[0])
        self.assertNotIn("worry", self.ass[0])
        self.assertEqual(self.rend[0][1].keys() - {"beats"}, set())
        self.assertNotIn("scene_starts", self.sfx[0]["overlay"])

    def test_disabled_ignores_cached_v2(self):
        self.cfg.raw.setdefault("shorts_v2", {})["enabled"] = False
        did = self._draft({"shorts_v2": V2})
        self._render(did)
        self.sch.assert_not_called()
        self.assertNotIn("scenes", self.ass[0])

    def test_success_passes_scenes_worry_cuts_and_sfx(self):
        did = self._draft({"shorts_v2": V2, "data_card": {"cve_id": "CVE-2025-1", "cvss": 9.8}})
        self._render(did)
        self.assertEqual(self.ass[0]["scenes"], SCHED["scenes"])
        self.assertEqual(self.ass[0]["worry"], SCHED["worry"])
        self.assertIn("card", self.ass[0])  # no cve scene: the card overlay stays
        self.assertEqual(self.rend[0][1]["cuts"], [1.5, 3.0])
        self.assertEqual(self.rend[0][1]["punch_scale"], 1.08)
        self.assertEqual(self.sfx[0]["overlay"]["scene_starts"], [2.0, 4.6])
        self.assertIn("card", self.sfx[0]["overlay"])
        self.llm.assert_not_called()  # cached: no visuals LLM call on re-render

    def test_cve_scene_drops_card_kwarg_but_sfx_keeps_it(self):
        sched = dict(SCHED, scenes=[{"type": "cve", "s": 3.0, "e": 5.0}])
        did = self._draft({"shorts_v2": V2, "data_card": {"cve_id": "CVE-2025-1", "cvss": 9.8}})
        self._render(did, sched=sched)
        self.assertNotIn("card", self.ass[0])
        self.assertIn("card", self.sfx[0]["overlay"])

    def test_punch_in_off_no_cuts(self):
        self.cfg.raw.setdefault("shorts_v2", {})["punch_in"] = False
        did = self._draft({"shorts_v2": V2})
        self._render(did)
        self.assertNotIn("cuts", self.rend[0][1])
        self.assertEqual(self.ass[0]["scenes"], SCHED["scenes"])

    def test_schedule_exception_renders_plain(self):
        did = self._draft({"shorts_v2": V2, "data_card": {"cve_id": "CVE-2025-1", "cvss": 9.8}})
        self._render(did, sched_exc=RuntimeError("bad"))
        self.assertNotIn("scenes", self.ass[0])
        self.assertNotIn("worry", self.ass[0])
        self.assertIn("card", self.ass[0])
        self.assertEqual(set(self.rend[0][1]) - {"beats"}, set())
        self.assertNotIn("scene_starts", self.sfx[0]["overlay"])
        self.tg.send_video.assert_called_once()

    def test_broll_retry_passes_no_cuts(self):
        self.cfg.raw.setdefault("shorts_v2", {})["motion"] = False  # blur-less: first retry is the b-roll one
        did = self._draft({"shorts_v2": V2})
        self._render(did, broll=True, render_fail_first=True)
        self.assertEqual(len(self.rend), 2)
        self.assertIn("cuts", self.rend[0][1])
        self.assertIsNone(self.rend[1][0])
        self.assertNotIn("cuts", self.rend[1][1])
        self.assertNotIn("punch_scale", self.rend[1][1])

    def _v2cfg(self, **kw):
        self.cfg.raw.setdefault("shorts_v2", {}).update(kw)

    def test_blur_windows_passed_when_motion_blur_and_clips(self):
        self._v2cfg(motion=True, blur_behind=True)
        self._render(self._draft({"shorts_v2": V2}), broll=True)
        from cybershorts import shorts_scenes
        self.assertEqual(self.rend[0][1]["blur_windows"],
                         shorts_scenes.blur_windows(SCHED["scenes"], SCHED["worry"]))
        self.assertTrue(self.rend[0][1]["blur_windows"])

    def test_no_blur_windows_when_motion_off_blur_off_or_no_clips(self):
        for kw, broll in (({"motion": False}, True), ({"motion": True, "blur_behind": False}, True),
                          ({"motion": True, "blur_behind": True}, False)):
            with self.subTest(kw=kw, broll=broll):
                self._v2cfg(**kw)
                self._render(self._draft({"shorts_v2": V2}), broll=broll)
                self.assertNotIn("blur_windows", self.rend[0][1])
                self.assertEqual(self.rend[0][1]["cuts"], [1.5, 3.0])

    def test_no_blur_windows_without_v2(self):
        self._v2cfg(motion=True, blur_behind=True)
        self._render(self._draft(), broll=True)
        self.assertNotIn("blur_windows", self.rend[0][1])

    def test_blur_failure_retries_without_blur_keeping_cuts_and_clips(self):
        self._v2cfg(motion=True, blur_behind=True)
        self._render(self._draft({"shorts_v2": V2}), broll=True, render_fail_first=True)
        self.assertEqual(len(self.rend), 2)
        self.assertIn("blur_windows", self.rend[0][1])
        self.assertNotIn("blur_windows", self.rend[1][1])
        self.assertEqual(self.rend[1][1]["cuts"], [1.5, 3.0])
        self.assertIsNotNone(self.rend[1][0])  # still has b-roll

    def test_blur_then_broll_retry_order(self):
        self._v2cfg(motion=True, blur_behind=True)
        self._render(self._draft({"shorts_v2": V2}), broll=True, render_fail_first=2)
        self.assertEqual(len(self.rend), 3)
        self.assertIn("blur_windows", self.rend[0][1])
        self.assertIsNotNone(self.rend[1][0])
        self.assertNotIn("blur_windows", self.rend[1][1])
        self.assertIsNone(self.rend[2][0])
        self.assertNotIn("cuts", self.rend[2][1])
        self.assertNotIn("blur_windows", self.rend[2][1])

    def test_broll_off_still_cuts_and_scenes(self):
        self.cfg.raw.setdefault("broll", {})["provider"] = "none"
        did = self._draft({"shorts_v2": V2})
        self._render(did)
        self.assertEqual(self.rend[0][1]["cuts"], [1.5, 3.0])

    def test_write_ass_failure_falls_back_to_plain(self):
        did = self._draft({"shorts_v2": V2, "data_card": {"cve_id": "CVE-2025-1", "cvss": 9.8}})
        sched = dict(SCHED, scenes=[{"type": "cve", "s": 3.0, "e": 5.0}])
        calls = {"n": 0}

        def boom(*a, **k):
            calls["n"] += 1
            if k.get("scenes") or k.get("worry"):
                raise ValueError("bad ass")
            Path(a[5]).write_text("x")
        self.ass, self.rend, self.sfx = [], [], []
        with mock.patch("cybershorts.captions.write_ass", side_effect=boom) as wa:
            did2 = did
            # reuse the harness but with our failing write_ass: patch order makes ours the inner one
            self._render_with(did2, sched, wa)
        kws = [c.kwargs for c in wa.call_args_list]
        self.assertEqual(len(kws), 2)
        self.assertTrue(kws[0].get("scenes") or kws[0].get("worry"))
        self.assertNotIn("scenes", kws[1])
        self.assertNotIn("worry", kws[1])
        self.assertIn("card", kws[1])                 # original overlay kwargs restored
        self.assertNotIn("cuts", self.rend[0][1])     # plain render
        self.assertNotIn("scene_starts", self.sfx[0]["overlay"])

    def _render_with(self, did, sched, wa):
        self.rend, self.sfx = [], []
        tg = mock.Mock()
        tg.send_video.return_value = {"result": {"message_id": 7}}

        def rend(cfg, audio, assf, clips, out, **k):
            self.rend.append((clips, k))
            Path(out).write_bytes(b"fake")

        def sfx(cfg, did_, wav, **k):
            self.sfx.append(k)
            return None

        with mock.patch("subprocess.run", side_effect=_fake_run([])), \
             mock.patch("cybershorts.captions.transcribe_words", return_value=_words()), \
             mock.patch("cybershorts.visuals.fetch_broll_set", side_effect=lambda *a, **k: []), \
             mock.patch("cybershorts.render.render", side_effect=rend), \
             mock.patch("cybershorts.sound.short_sfx", side_effect=sfx), \
             mock.patch("cybershorts.shorts_scenes.schedule", return_value=sched), \
             mock.patch("cybershorts.pipeline._telegram", return_value=tg):
            self.pipeline.render_draft(self.cfg, did)
        self.tg = tg

    def test_header_matches_kept_scenes(self):
        did = self._draft({"shorts_v2": V2})
        self._render(did, sched=dict(SCHED, scenes=[{"type": "stat", "s": 2.0, "e": 4.5}], worry=None))
        caption = self.tg.send_video.call_args[0][1]
        self.assertIn("🎬 stat", caption)
        self.assertNotIn("scam", caption)
        self.assertNotIn("Worry", caption)
        did = self._draft({"shorts_v2": V2})
        self._render(did, sched={"scenes": [], "worry": None, "cuts": []})
        self.assertNotIn("🎬", self.tg.send_video.call_args[0][1])

    def test_header_line(self):
        did = self._draft({"shorts_v2": V2})
        self._render(did)
        caption = self.tg.send_video.call_args[0][1]
        self.assertIn("🎚 Worry 4/5 · 🎬 scam, stat", caption)

    def test_header_parts_only_when_present(self):
        f = self.pipeline._shorts_v2_header
        self.assertEqual(f({}), "")
        self.assertEqual(f({"shorts_v2": {"worry": {"level": 2}}}), "🎚 Worry 2/5")
        self.assertEqual(f({"shorts_v2": {"scenes": [{"type": "flow"}, {"type": "flow"}]}}), "🎬 flow")


class MakeDraft(Base):
    def _run(self, *, kind="regular", v2=V2, v2_exc=None):
        c = self.cfg.raw
        c.setdefault("news", {})["fetch_full_text"] = False
        c.setdefault("llm", {})["fact_check"] = False
        c.setdefault("llm", {})["hooks"] = 1
        raw = {"on_screen_title": "Update your phone", "script": SCRIPT, "youtube_title": "Update now #Shorts",
               "description": "Phones need an update. Source: http://x/a\n#a #b #c", "hashtags": ["a", "b", "c"],
               "pexels_query": "phone", "keywords": ["update"],
               "data_card": {"cve_id": "CVE-2025-1111", "cvss": 9.8, "severity": "critical"}}
        story = {"title": "Phone flaw", "summary": "S", "url": "http://x/a", "source": "Src"}
        tg = mock.Mock()
        tg.send_video.return_value = {"result": {"message_id": 7}}
        self.views = []

        def fake_voice(cfg, did, data, wav=None):
            p = cfg.path("work") / f"draft_{did}.wav"
            p.write_bytes(b"fake")
            conn = self.db.connect(cfg)
            self.db.update_draft(conn, did, audio_path=str(p))
            conn.close()

        def fake_v2(cfg, story_, data):
            self.views.append(dict(data))
            if v2_exc:
                raise v2_exc
            return dict(v2) if v2 else None

        def words(cfg, wav, script):
            toks = [t for t in script.split() if re.sub(r"[^a-z0-9]", "", t.lower())]
            per = DURATION / len(toks)
            return [(i * per, (i + 1) * per, t) for i, t in enumerate(toks)]

        card = {"cve_id": "CVE-2025-1111", "cvss": 9.8, "severity": "critical"}
        with mock.patch("cybershorts.writer.chat", return_value=json.dumps(raw)), \
             mock.patch("cybershorts.pipeline._confirmed_card", return_value=card), \
             mock.patch("cybershorts.shorts_scenes.schedule", return_value=SCHED), \
             mock.patch("cybershorts.shorts_visuals.write_shorts_visuals", side_effect=fake_v2) as llm, \
             mock.patch("subprocess.run", side_effect=_fake_run([])), \
             mock.patch("cybershorts.pipeline._voice", side_effect=fake_voice), \
             mock.patch("cybershorts.captions.transcribe_words", side_effect=words), \
             mock.patch("cybershorts.visuals.fetch_broll_set", return_value=[]), \
             mock.patch("cybershorts.pipeline._telegram", return_value=tg), \
             mock.patch("cybershorts.pipeline._notify"):
            did = self.pipeline.make_draft_for_story(self.cfg, story, kind=kind)
        self.llm = llm
        self.tg = tg
        return json.loads(self.db.get_draft(self.conn, did)["data_json"])

    def test_stored_and_card_passed(self):
        data = self._run()
        self.assertEqual(data["shorts_v2"], V2)
        self.assertEqual(self.views[0]["card"]["cve_id"], "CVE-2025-1111")
        self.assertNotIn("card", data)  # persisted data is not polluted
        self.assertIn("🎚 Worry 4/5 · 🎬 scam, stat", self.tg.send_video.call_args[0][1])

    def test_breaking_gets_v2(self):
        data = self._run(kind="breaking")
        self.assertTrue(data["breaking"])
        self.assertEqual(data["shorts_v2"], V2)

    def test_llm_failure_none_and_exception_leave_no_key(self):
        for kw in ({"v2": None}, {"v2_exc": RuntimeError("down")}):
            with self.subTest(kw=kw):
                data = self._run(**kw)
                self.assertNotIn("shorts_v2", data)
                self.assertNotIn("🎚", self.tg.send_video.call_args[0][1])
                self.tg.send_video.assert_called_once()
                self.conn.execute("delete from drafts")
                self.conn.commit()

    def test_disabled_never_calls(self):
        self.cfg.raw.setdefault("shorts_v2", {})["enabled"] = False
        data = self._run()
        self.llm.assert_not_called()
        self.assertNotIn("shorts_v2", data)




class TitleFades(unittest.TestCase):
    def _ass(self, motion):
        from cybershorts import captions, config
        cfg = config.load()
        cfg.raw.setdefault("shorts_v2", {})["motion"] = motion
        scenes = [{"type": "scam", "s": 4.0, "e": 6.0}]
        worry = {"level": 3, "s": 12.0, "e": 14.0}
        beats = [0.0, 8.0, 16.0, 20.0]
        return captions.build_ass([], cfg, "Big flaw", "@h", 20.0, beats=beats,
                                  scenes=scenes, worry=worry)

    def _titles(self, ass):
        return [ln for ln in ass.splitlines() if ",Title,," in ln]

    def test_motion_on_fades_at_hide_edges(self):
        t = self._titles(self._ass(True))
        self.assertTrue(any("\\fad(0,250)" in x for x in t))
        self.assertTrue(any("\\fad(250,0)" in x for x in t))
        self.assertTrue(any("\\fad(250,250)" in x for x in t))

    def test_motion_off_has_no_title_fades(self):
        self.assertFalse(any("\\fad" in x for x in self._titles(self._ass(False))))


if __name__ == "__main__":
    unittest.main()
