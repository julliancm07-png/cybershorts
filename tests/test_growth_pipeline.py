"""Growth v1 pipeline: titles, episode numbering, end-to-end mocked draft, switches, publish warning."""
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.test_sound_regression import DURATION, _fake_run


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db, growth, pipeline

        self.db, self.growth, self.pipeline = db, growth, pipeline
        self.cfg = config.load()
        self.cfg.telegram_bot_token, self.cfg.telegram_chat_id = "t", "1"
        self.conn = db.connect(self.cfg)
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def draft(self, series="Daily Cyber Brief", status="rendered", kind="regular", data=None):
        d = {"youtube_title_base": "Base title #Shorts", "series": series} if data is None else data
        return self.db.create_draft(self.conn, "http://x", status, json.dumps(d), kind=kind, series=series)

    def apply(self, did, data=None):
        row = self.db.get_draft(self.conn, did)
        return self.growth.apply_episode(self.cfg, self.conn, did, data or json.loads(row["data_json"]))


class TitleTests(Base):
    def units(self, s):
        return len(s.encode("utf-16-le")) // 2

    def test_plain_and_label(self):
        g = self.growth
        self.assertEqual(g.fit_title(self.cfg, "Phone flaw #Shorts"), "Phone flaw #Shorts")
        self.assertEqual(g.fit_title(self.cfg, "Phone flaw #Shorts", "Daily Cyber Brief", 4),
                         "Phone flaw | Daily Cyber Brief #4 #Shorts")

    def test_limit_with_siren_prefix_and_emoji_units(self):
        g = self.growth
        base = "🚨 " + "word " * 30 + "#Shorts"
        t = g.fit_title(self.cfg, base, "Daily Cyber Brief", 12)
        self.assertLessEqual(self.units(t), 100)
        self.assertTrue(t.startswith("🚨 "))
        self.assertTrue(t.endswith(" | Daily Cyber Brief #12 #Shorts"))
        self.assertIn("…", t)
        # emoji count as 2 units: 45 emoji = 90 units, no label room
        t2 = g.fit_title(self.cfg, "😀" * 45 + " #Shorts", "Daily Cyber Brief", 3)
        self.assertLessEqual(self.units(t2), 100)

    def test_existing_shorts_not_duplicated(self):
        t = self.growth.fit_title(self.cfg, "A #shorts #Shorts", "S", 1)
        self.assertEqual(t.lower().count("#shorts"), 1)

    def test_label_dropped_when_it_cannot_fit(self):
        long_name = "Extremely Long Series Name " * 3
        t = self.growth.fit_title(self.cfg, "Short body #Shorts", long_name, 7)
        self.assertEqual(t, "Short body #Shorts")
        t = self.growth.fit_title(self.cfg, "x" * 90 + " #Shorts", long_name, 7)
        self.assertLessEqual(self.units(t), 100)
        self.assertNotIn("Extremely", t)

    def test_long_body_always_within_limit(self):
        t = self.growth.fit_title(self.cfg, "y" * 300, None, None)
        self.assertEqual(self.units(t), 100)
        self.assertTrue(t.endswith("… #Shorts"))

    def test_formats_and_badge(self):
        g = self.growth
        item = g.series_item(self.cfg, "daily cyber brief")
        self.assertEqual(g.badge_text(self.cfg, item, 5), "DAILY CYBER BRIEF #5")
        self.assertEqual(g.episode_label(self.cfg, "Patch This Now", 2), "Patch This Now #2")
        self.assertIsNone(g.default_series(self.cfg, breaking=True))
        self.assertEqual(g.default_series(self.cfg)["name"], "Daily Cyber Brief")
        self.cfg.raw["series"]["default"]["breaking"] = True
        self.assertIsNotNone(g.default_series(self.cfg, breaking=True))


class EpisodeTests(Base):
    def test_first_is_one_and_rerender_stable(self):
        a = self.draft()
        out = self.apply(a)
        self.assertEqual(out["episode"], 1)
        self.assertEqual(out["youtube_title"], "Base title | Daily Cyber Brief #1 #Shorts")
        self.assertEqual(self.apply(a)["episode"], 1)
        self.assertEqual(self.db.get_draft(self.conn, a)["episode"], 1)

    def test_legacy_pending_and_rejected(self):
        for _ in range(3):  # legacy drafts: numbered by count, no episode column
            self.draft(data={})
        a = self.draft()
        self.assertEqual(self.apply(a)["episode"], 4)
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 5)
        self.db.update_draft(self.conn, a, status="rejected")
        self.assertEqual(self.apply(b)["episode"], 4)  # later drafts fill the gap on re-render

    def test_rejected_gap_filled_and_failed_recap_excluded(self):
        a = self.draft()
        self.db.update_draft(self.conn, a, status="rejected")
        self.draft(status="failed")
        self.draft(kind="recap")
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 1)

    def test_per_series_counting(self):
        self.draft(series="Other")
        a = self.draft()
        self.assertEqual(self.apply(a)["episode"], 1)

    def test_published_number_not_reissued(self):
        a, b = self.draft(), self.draft()
        self.apply(a), self.apply(b)
        self.db.update_draft(self.conn, a, status="rejected")
        c = self.draft()
        self.assertEqual(self.apply(c)["episode"], 3)

    def test_two_threads_differ(self):
        a, b = self.draft(), self.draft()
        got = []

        def work(i):
            conn = self.db.connect(self.cfg)
            try:
                got.append(self.growth.apply_episode(
                    self.cfg, conn, i, {"youtube_title_base": "T #Shorts", "series": "Daily Cyber Brief"})["episode"])
            finally:
                conn.close()

        ts = [threading.Thread(target=work, args=(i,)) for i in (a, b)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(got), [1, 2])

    def test_switch_off_and_old_drafts_unchanged(self):
        a = self.draft()
        self.apply(a)
        self.cfg.raw["series"]["episodes"] = False
        out = self.apply(a)
        self.assertNotIn("episode", out)
        self.assertEqual(out["youtube_title"], "Base title #Shorts")
        self.assertIsNone(self.db.get_draft(self.conn, a)["episode"])
        old = {"youtube_title": "Old #Shorts", "series": "Daily Cyber Brief"}
        self.assertIs(self.growth.apply_episode(self.cfg, self.conn, a, old), old)

    def test_breaking_label_follows_default_breaking(self):
        d = {"youtube_title_base": "🚨 Big #Shorts", "series": "Daily Cyber Brief", "breaking": True}
        a = self.draft(data=d)
        self.assertNotIn("episode", self.apply(a, d))
        self.cfg.raw["series"]["default"]["breaking"] = True
        self.assertEqual(self.apply(a, d)["youtube_title"], "🚨 Big | Daily Cyber Brief #1 #Shorts")

    def test_description_and_tiktok_caption(self):
        d = {"youtube_title_base": "T #Shorts", "series": "Daily Cyber Brief", "promise": "Promise here.",
             "description_base": "First one. Second.\nSource: http://x\n#a #b", "hashtags": ["a", "b"]}
        a = self.draft(data=d)
        out = self.apply(a, d)
        self.assertTrue(out["description"].startswith("Promise here.\nDaily Cyber Brief #1\n\nFirst one."))
        self.assertEqual(out["tiktok_caption"], "Promise here. Daily Cyber Brief #1: First one. #a #b")
        self.assertEqual(self.pipeline.tiktok_caption(out), out["tiktok_caption"])
        self.cfg.raw["channel"]["promise_in_metadata"] = False
        out = self.apply(a, d)
        self.assertEqual(out["description"].split("\n")[0], "Daily Cyber Brief #1")
        self.assertNotIn("Promise", out["tiktok_caption"])


class OverlayAndCaptionTests(Base):
    DATA = {"series": "Daily Cyber Brief", "episode": 3, "hook_text": "Update your phone", "promise": "P.",
            "cta": "Follow so you hear first."}

    def test_overlay_kwargs_and_switches(self):
        ex = self.pipeline._overlay_kwargs(self.cfg, dict(self.DATA))
        self.assertEqual(ex["badge"], "DAILY CYBER BRIEF #3")
        self.assertEqual((ex["hook_text"], ex["cta"], ex["promise"]),
                         ("Update your phone", "Follow so you hear first.", "P."))
        c = self.cfg.raw
        c["series"]["episodes"] = False
        c["captions"]["hook_text"] = False
        c["channel"]["cta"] = False
        c["channel"]["promise"] = ""
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, dict(self.DATA)), {})

    def test_item_series_numbered_and_breaking_wins(self):
        d = dict(self.DATA, series="Patch This Now")
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, d)["badge"], "PATCH THIS NOW #3")
        d.pop("episode")
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, d)["badge"], "PATCH THIS NOW")
        d = dict(self.DATA, breaking=True)
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, d)["badge"], "BREAKING")

    def test_old_data_unchanged(self):
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, {"series": "Patch This Now"}),
                         {"badge": "PATCH THIS NOW"})
        self.assertEqual(self.pipeline._overlay_kwargs(self.cfg, {"series": "Daily Cyber Brief"}), {})

    def test_telegram_caption_header_and_limit(self):
        data = dict(self.DATA, on_screen_title="T", script="word " * 200, episode_label="Daily Cyber Brief #3",
                    consumer_score=8, affects="iPhone users", hooks=["a", "b", "c"], hook_index=0,
                    description="D. " * 50, hashtags=["a"], tiktok_caption="x " * 400,
                    fact_check={"ok": False, "issues": ["i" * 150] * 5})
        cap = self.pipeline._telegram_caption(data, "http://x/y", 9)
        self.assertLessEqual(len(cap), 1024)
        for want in ("📺 Daily Cyber Brief #3", "👥 iPhone users · 8/10", "🪧 Update your phone",
                     "📣 Follow so you hear first."):
            self.assertIn(want, cap)

    def test_tiktok_caption_unchanged_without_field(self):
        d = {"description": "One. Two.", "hashtags": ["a"]}
        self.assertEqual(self.pipeline.tiktok_caption(d), "One. #a")


class EndToEnd(Base):
    SCRIPT = "Your phone needs an update today.\n\nAttackers are using a flaw now.\n\nInstall the update."

    def raw(self, **kw):
        d = {"on_screen_title": "Update your phone", "script": self.SCRIPT, "youtube_title": "Update your phone now #Shorts",
             "description": "Phones need an update. Source: http://x/a\n#a #b #c", "hashtags": ["a", "b", "c"],
             "hook_text": "Patch now or get hacked", "cta": "Follow so you hear about the next one first.",
             "pexels_query": "phone", "keywords": ["update"]}
        d.update(kw)
        return d

    def run_draft(self, mode="tts", raw=None, story=None, kind="regular"):
        self.cfg.raw.setdefault("news", {})["fetch_full_text"] = False
        self.cfg.raw.setdefault("llm", {})["fact_check"] = False
        self.cfg.raw.setdefault("llm", {})["hooks"] = 1
        self.cfg.raw.setdefault("voice", {})["mode"] = mode
        story = story or {"title": "Phone flaw", "summary": "S", "url": "http://x/a", "source": "Src",
                          "consumer_score": 9, "affects": "iPhone users"}
        self.tg = mock.Mock()
        self.tg.send_video.return_value = {"result": {"message_id": 7}}
        self.calls = []

        def fake_voice(cfg, did, data, wav=None):
            p = cfg.path("work") / f"draft_{did}.wav"
            p.write_bytes(b"fake")
            c = self.db.connect(cfg)
            self.db.update_draft(c, did, audio_path=str(p))
            c.close()
            return p

        def words(cfg, wav, script):
            toks = [t for t in script.split() if re.sub(r"[^a-z0-9]", "", t.lower())]
            per = DURATION / len(toks)
            return [(i * per, (i + 1) * per, t) for i, t in enumerate(toks)]

        def fake_broll(cfg_, n, query, prefix, **kw):
            out = []
            for i in range(n):
                p = Path(f"{prefix}_{i}.mp4")
                p.write_bytes(b"fake")
                out.append(p)
            return out

        with mock.patch("cybershorts.writer.chat", return_value=json.dumps(raw or self.raw())), \
             mock.patch("subprocess.run", side_effect=_fake_run(self.calls)), \
             mock.patch("cybershorts.pipeline._voice", side_effect=fake_voice), \
             mock.patch("cybershorts.captions.transcribe_words", side_effect=words), \
             mock.patch("cybershorts.visuals.fetch_broll_set", side_effect=fake_broll), \
             mock.patch("cybershorts.pipeline._telegram", return_value=self.tg), \
             mock.patch("cybershorts.pipeline._notify"):
            did = self.pipeline.make_draft_for_story(self.cfg, story, kind=kind)
            self.did = did
            if mode == "record":
                self.assertEqual(self.db.get_draft(self.conn, did)["status"], "awaiting_voice")
                self.attach(did)
        return did

    def attach(self, did):
        ogg = self.cfg.path("work") / "v.ogg"
        ogg.write_bytes(b"fake")
        self.pipeline.attach_voice(self.cfg, did, ogg)

    def check(self, did):
        row = self.db.get_draft(self.conn, did)
        data = json.loads(row["data_json"])
        self.assertEqual(row["status"], "rendered")
        self.assertEqual(row["episode"], 1)
        self.assertEqual(row["consumer_score"], 9)
        self.assertEqual(data["youtube_title"], "Update your phone now | Daily Cyber Brief #1 #Shorts")
        self.assertTrue(data["description"].startswith(
            "Cyber news that actually affects you, in under a minute.\nDaily Cyber Brief #1\n\n"))
        self.assertIn("Source: http://x/a", data["description"])
        self.assertTrue(data["tiktok_caption"].endswith("#DailyCyberBrief #a #b #c"))
        self.assertIn("Daily Cyber Brief #1: Phones need an update.", data["tiktok_caption"])
        ass = (self.cfg.path("work") / f"draft_{did}.ass").read_text(encoding="utf-8")
        self.assertIn("DAILY CYBER BRIEF #1", ass)
        self.assertIn("PATCH NOW OR\\NGET HACKED", ass)
        caption = self.tg.send_video.call_args[0][1]
        self.assertLessEqual(len(caption), 1024)
        self.assertIn("📺 Daily Cyber Brief #1", caption)
        self.assertIn("👥 iPhone users · 9/10", caption)
        self.assertIn("🪧 Patch now or get hacked", caption)
        self.assertIn("📣 Follow so you hear about the next one first.", caption)
        self.assertEqual(self.db.kv_get(self.conn, "last_cta"), "Follow so you hear about the next one first.")
        self.assertTrue(data["script"].rstrip().endswith("Follow so you hear about the next one first."))
        return data

    def test_tts_draft_is_numbered_everywhere(self):
        did = self.run_draft()
        self.check(did)
        did2 = self.run_draft(story={"title": "T2", "summary": "S", "url": "http://x/b", "source": "S"},
                              raw=self.raw(cta="Follow for more phone news and scam alerts."))
        data = json.loads(self.db.get_draft(self.conn, did2)["data_json"])
        self.assertEqual(data["episode"], 2)
        self.assertIn("Daily Cyber Brief #2", data["youtube_title"])

    def test_record_mode_attach_voice_numbers(self):
        did = self.run_draft(mode="record")
        self.check(did)

    def test_publish_uses_composed_metadata_and_warns_on_drift(self):
        did = self.run_draft()
        video = self.cfg.path("videos") / f"draft_{did}.mp4"
        self.assertTrue(video.exists())
        yt = mock.Mock(return_value="YT1")
        with mock.patch("cybershorts.youtube.upload", yt):
            out = self.pipeline.publish(self.cfg, did, {"yt"})
        self.assertEqual(yt.call_args[0][2], "Update your phone now | Daily Cyber Brief #1 #Shorts")
        self.assertNotIn("Episode number changed", out)
        # an earlier live draft appears afterwards: a fresh calculation would now say #2
        early = self.db.create_draft(self.conn, "http://e", "rendered", "{}", series="Daily Cyber Brief")
        self.conn.execute("UPDATE drafts SET id=0 WHERE id=?", (early,))
        self.conn.commit()
        self.assertEqual(self.growth.peek_episode(self.conn, did, "Daily Cyber Brief"), 2)
        self.conn.execute("UPDATE drafts SET youtube_id=NULL, status='rendered' WHERE id=?", (did,))
        self.conn.commit()
        with mock.patch("cybershorts.youtube.upload", yt):
            out = self.pipeline.publish(self.cfg, did, {"yt"})
        self.assertIn("Episode number changed", out)

    def test_features_off_keeps_old_metadata(self):
        c = self.cfg.raw
        c.setdefault("series", {})["episodes"] = False
        c.setdefault("channel", {})["promise"] = ""
        did = self.run_draft()
        data = json.loads(self.db.get_draft(self.conn, did)["data_json"])
        self.assertEqual(data["youtube_title"], "Update your phone now #Shorts")
        self.assertTrue(data["description"].startswith("Phones need an update."))
        self.assertNotIn("episode", data)
        self.assertNotIn("youtube_title_base", data)


class MakeDraftRanking(Base):
    def test_ranks_then_picks_from_pool(self):
        cands = [{"title": f"T{i}", "url": f"http://x/{i}", "source": "s"} for i in range(12)]
        seen = {}

        def pick(cfg, c, recent, **kw):
            seen["n"] = len(c)
            return 1

        with mock.patch("cybershorts.news.fetch_candidates", return_value=cands), \
             mock.patch("cybershorts.news.rank_candidates", side_effect=lambda cfg, conn, c: list(reversed(c))), \
             mock.patch("cybershorts.writer.pick_story", side_effect=pick), \
             mock.patch("cybershorts.pipeline.make_draft_for_story", return_value=5) as mk:
            self.assertEqual(self.pipeline.make_draft(self.cfg), 5)
        self.assertEqual(seen["n"], 8)
        self.assertEqual(mk.call_args[0][1]["title"], "T10")

    def test_pro_audience_unranked_full_list(self):
        self.cfg.raw.setdefault("news", {})["audience"] = "pro"
        cands = [{"title": f"T{i}", "url": f"http://x/{i}", "source": "s"} for i in range(12)]
        rank = mock.Mock()
        with mock.patch("cybershorts.news.fetch_candidates", return_value=cands), \
             mock.patch("cybershorts.news.rank_candidates", rank), \
             mock.patch("cybershorts.writer.pick_story", return_value=0) as pick, \
             mock.patch("cybershorts.pipeline.make_draft_for_story", return_value=1):
            self.pipeline.make_draft(self.cfg)
        rank.assert_not_called()
        self.assertEqual(len(pick.call_args[0][1]), 12)

    def test_ranking_failure_falls_back(self):
        cands = [{"title": "A", "url": "http://x/1", "source": "s"}]
        with mock.patch("cybershorts.news.fetch_candidates", return_value=cands), \
             mock.patch("cybershorts.news.rank_candidates", side_effect=RuntimeError("boom")), \
             mock.patch("cybershorts.pipeline.make_draft_for_story", return_value=2) as mk:
            self.assertEqual(self.pipeline.make_draft(self.cfg), 2)
        self.assertEqual(mk.call_args[0][1]["title"], "A")


if __name__ == "__main__":
    unittest.main()
