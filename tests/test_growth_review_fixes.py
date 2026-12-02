"""Fixes from the growth v1 review: CTA dedupe, episode numbering liveness, hook overlap, caption wrapping,
badge shrink, Telegram caption trimming."""
import json
import sqlite3
import time
import unittest
from unittest import mock

from tests.test_growth_pipeline import Base as PipeBase, EndToEnd
from tests.test_growth_writer import GrowthWriterBase
from tests.test_pipeline_v3 import SwapHookBase, _data


class CtaOnce(GrowthWriterBase):
    def setUp(self):
        super().setUp()
        self.switches()
        self.cfg.raw["channel"]["ctas"] = ["Follow one.", "Follow two."]

    def count_follow(self, text):
        return sum(1 for p in text.split("\n\n") if "follow" in p.lower())

    def test_llm_script_ending_in_its_cta_has_it_once(self):
        cta = "Follow so you never miss the next scam."
        raw = self.raw(script=f"Hook here.\n\nBody text.\n\n{cta}", cta=cta, hook_text="Scam alert tonight")
        out, _ = self.run_write(raw)
        self.assertEqual(out["script"], f"Hook here.\n\nBody text.\n\n{cta}")
        self.assertEqual(self.count_follow(out["script"]), 1)

    def test_rejected_cta_leaves_only_the_fallback(self):
        bad = "Follow @mychannel for more!"
        raw = self.raw(script=f"Hook here.\n\nBody text.\n\n{bad}", cta=bad, hook_text="Scam alert tonight")
        out, _ = self.run_write(raw)
        self.assertNotIn("@", out["script"])
        self.assertEqual(out["script"].split("\n\n")[-1], "Follow one.")
        self.assertEqual(self.count_follow(out["script"]), 1)

    def test_voice_script_with_tags_is_deduped(self):
        cta = "Follow so you never miss the next scam."
        raw = self.raw(script=f"[curious] Hook here.\n\nBody text.\n\n[warm] {cta}", cta=cta,
                       hook_text="Scam alert tonight")
        with mock.patch("cybershorts.tags.tags_supported", return_value=True):
            out, _ = self.run_write(raw)
        self.assertEqual(self.count_follow(out["voice_script"]), 1)
        self.assertEqual(out["voice_script"].split("\n\n")[-1], cta)

    def test_apply_cta_strips_stacked_trailers(self):
        t = self.w.apply_cta("Hook.\n\nBody.\n\nFollow so X.\n\nBye now.", "Follow Y.", "Bye now.", "Follow so X.")
        self.assertEqual(t, "Hook.\n\nBody.\n\nFollow Y.")


class HookOverlap(GrowthWriterBase):
    def test_echoing_hook_text_is_dropped_distinct_kept(self):
        self.switches()
        script = "Your phone could be next.\n\nBody text.\n\nFollow so you know."
        out, _ = self.run_write(self.raw(script=script, hook_text="Your phone could be next"))
        self.assertNotIn("hook_text", out)
        out, _ = self.run_write(self.raw(script=script, hook_text="Scammers want your toll money"))
        self.assertEqual(out["hook_text"], "Scammers want your toll money")

    def test_overlap_helper(self):
        f = self.w.hook_overlaps_opening
        self.assertTrue(f("YOUR PHONE COULD BE NEXT", "[x] Your phone could get a text.\n\nMore."))
        self.assertFalse(f("Toll scam is spreading", "Your phone could get a text.\n\nMore."))
        self.assertFalse(f("", "Anything."))

    def test_fact_check_names_hook_text_only_when_present(self):
        seen = []

        def fake(cfg, messages, **k):
            seen.append(messages[0]["content"])
            return json.dumps({"issues": []})

        with mock.patch.object(self.w, "chat", fake):
            self.w.fact_check(self.cfg, self.story, {"script": "A.", "hook_text": "H"})
            self.w.fact_check(self.cfg, self.story, {"script": "A."})
        self.assertIn("description, hook_text or alternative", seen[0])
        self.assertNotIn("hook_text", seen[1])


class SwapHookDropsEchoingHook(SwapHookBase):
    def test_swap_drops_hook_text_that_now_echoes_opening(self):
        data = _data(hooks=["Hook one.", "Alt two scam text.", "Alt three."], hook_index=0,
                     hook_text="Alt two scam text", script="Hook one.\n\nBody.\n\nFollow for daily cyber news.")
        self.db_update(self.did, data)
        self.swap(2)
        saved = json.loads(self.row(self.did)["data_json"])
        self.assertNotIn("hook_text", saved)

    def test_swap_keeps_distinct_hook_text(self):
        data = _data(hooks=["Hook one.", "Alt two.", "Alt three."], hook_index=0, hook_text="Something else entirely")
        self.db_update(self.did, data)
        self.swap(2)
        self.assertEqual(json.loads(self.row(self.did)["data_json"])["hook_text"], "Something else entirely")

    def db_update(self, did, data):
        conn = self.db.connect(self.cfg)
        self.db.update_draft(conn, did, data_json=json.dumps(data))
        conn.close()


class Numbering(PipeBase):
    def set_age(self, did, hours):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - hours * 3600))
        self.conn.execute("UPDATE drafts SET updated_at=? WHERE id=?", (ts, did))
        self.conn.commit()

    def test_breaking_drafts_not_counted_when_not_numbered(self):
        self.draft(kind="breaking")
        self.draft(kind="breaking")
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 1)  # default series.default.breaking is false
        self.assertEqual(self.growth.peek_episode(self.conn, b, "Daily Cyber Brief", self.cfg), 1)

    def test_breaking_drafts_counted_when_numbered(self):
        self.cfg.raw["series"]["default"]["breaking"] = True
        a = self.draft(kind="breaking", data={"youtube_title_base": "T", "series": "Daily Cyber Brief",
                                              "breaking": True})
        self.assertEqual(self.apply(a)["episode"], 1)
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 2)
        self.assertEqual(self.growth.peek_episode(self.conn, b, "Daily Cyber Brief", self.cfg), 2)

    def test_peek_matches_assign(self):
        self.draft(kind="breaking")
        self.draft(status="rejected")
        b = self.draft()
        self.assertEqual(self.growth.peek_episode(self.conn, b, "Daily Cyber Brief", self.cfg),
                         self.apply(b)["episode"])

    def test_stale_unactioned_drafts_free_their_number(self):
        a, b = self.draft(), self.draft()
        self.assertEqual(self.apply(a)["episode"], 1)
        self.assertEqual(self.apply(b)["episode"], 2)
        self.conn.execute("UPDATE drafts SET youtube_id='YT', status='published' WHERE id=?", (a,))
        self.conn.commit()
        self.set_age(b, 100)  # rendered, never uploaded, older than 48h: its #2 is free again
        c = self.draft()
        self.assertEqual(self.apply(c)["episode"], 2)

    def test_stale_not_applied_to_uploaded_or_fresh(self):
        a = self.draft()
        self.apply(a)
        self.conn.execute("UPDATE drafts SET youtube_id='YT' WHERE id=?", (a,))
        self.conn.commit()
        self.set_age(a, 100)
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 2)

    def test_stale_hours_configurable_and_zero_disables(self):
        a = self.draft()
        self.apply(a)
        self.set_age(a, 10)
        self.cfg.raw["series"]["stale_hours"] = 5
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 1)

    def test_stale_hours_zero_disables(self):
        a = self.draft()
        self.apply(a)
        self.set_age(a, 1000)
        self.cfg.raw["series"]["stale_hours"] = 0
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 2)

    def test_failed_publish_with_video_keeps_number(self):
        a = self.draft()
        self.apply(a)
        self.conn.execute("UPDATE drafts SET status='failed', video_path='/v/a.mp4' WHERE id=?", (a,))
        self.conn.commit()
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 2)

    def test_failed_render_without_video_frees_number(self):
        a = self.draft()
        self.apply(a)
        self.conn.execute("UPDATE drafts SET status='failed' WHERE id=?", (a,))
        self.conn.commit()
        b = self.draft()
        self.assertEqual(self.apply(b)["episode"], 1)

    def test_episode_warning_counts_only_published(self):
        a = self.draft()
        b = self.draft()
        self.apply(a)
        data = self.apply(b)  # #2
        self.conn.execute("UPDATE drafts SET status='failed', video_path='/v/a.mp4' WHERE id=?", (a,))
        self.conn.commit()
        self.assertIn("series is at #1", self.pipeline._episode_warning(self.cfg, b, data))
        self.conn.execute("UPDATE drafts SET status='published' WHERE id=?", (a,))
        self.conn.commit()
        self.assertEqual(self.pipeline._episode_warning(self.cfg, b, data), "")


class RenderSurvivesNumberingError(EndToEnd):
    def test_lock_error_renders_unnumbered(self):
        with mock.patch("cybershorts.growth.apply_episode", side_effect=sqlite3.OperationalError("database is locked")):
            did = self.run_draft()
        row = self.db.get_draft(self.conn, did)
        self.assertEqual(row["status"], "rendered")
        data = json.loads(row["data_json"])
        self.assertNotIn("episode", data)
        self.assertNotIn("DAILY CYBER BRIEF #", (self.cfg.path("work") / f"draft_{did}.ass").read_text(encoding="utf-8"))

    def test_long_tiktok_caption_goes_to_follow_up_message(self):
        long_first = "Phones " + "need an update right away " * 40 + "today."
        did = self.run_draft(raw=self.raw(description=f"{long_first} Source: http://x/a\n#a #b #c"))
        caption = self.tg.send_video.call_args[0][1]
        self.assertLessEqual(len(caption), 1024)
        self.assertEqual(self.tg.send_message.call_count, 1)
        follow = self.tg.send_message.call_args[0][0]
        self.assertIn("<code>", follow)
        self.assertIn("need an update right away", follow)
        self.assertEqual(self.db.get_draft(self.conn, did)["status"], "rendered")


class TelegramCaption(PipeBase):
    def data(self, tt_len, issues=5):
        return {"on_screen_title": "T" * 40, "script": "word " * 200, "episode_label": "Daily Cyber Brief #3",
                "consumer_score": 8, "affects": "iPhone users", "hooks": ["a" * 80, "b" * 80, "c" * 80],
                "hook_index": 0, "hook_text": "Update now", "cta": "Follow so you hear first.",
                "tiktok_caption": "tt " * (tt_len // 3), "hashtags": ["a"],
                "fact_check": {"ok": False, "issues": ["i" * 140] * issues}}

    def test_issues_trimmed_before_tiktok_caption(self):
        d = self.data(480)
        cap, follow = self.pipeline._telegram_caption_parts(d, "http://x/y", 9)
        self.assertLessEqual(len(cap), 1024)
        self.assertEqual(follow, "")
        self.assertIn(d["tiktok_caption"], cap)
        self.assertIn("TikTok caption (tap to copy)", cap)

    def test_worst_case_tiktok_caption_moves_to_follow_up(self):
        d = self.data(1900)
        cap, follow = self.pipeline._telegram_caption_parts(d, "http://x/y", 9)
        self.assertLessEqual(len(cap), 1024)
        self.assertNotIn("<code>", cap)
        self.assertTrue(follow.startswith("TikTok caption (tap to copy): <code>"))
        self.assertTrue(follow.endswith("</code>"))
        self.assertIn(d["tiktok_caption"].strip(), follow)
        self.assertEqual(self.pipeline._telegram_caption(d, "http://x/y", 9), cap)

    def test_caption_never_ends_inside_a_tag(self):
        for n in (100, 400, 700, 1000, 2000):
            cap, _ = self.pipeline._telegram_caption_parts(self.data(n), "http://x/y", 9)
            self.assertEqual(cap.count("<code>"), cap.count("</code>"))
            self.assertEqual(cap.count("<b>"), cap.count("</b>"))


class Wrapping(unittest.TestCase):
    def setUp(self):
        from cybershorts import captions

        self.c = captions

    def test_wrap_is_balanced_with_no_stray_word(self):
        words = "Follow so the next scam doesn't catch you off guard.".split()
        lines = self.c._wrap_est(words, 57, 900, 0.55)
        self.assertEqual(len(lines), 2)
        self.assertGreater(len(lines[-1].split()), 1)
        self.assertLess(abs(len(lines[0]) - len(lines[1])), 12)

    def test_hook_wrap_no_stray_last_word(self):
        fs, lines, _cy = self.c._hook_layout(1080, 1920, "Your phone could be next", 92)
        self.assertEqual(len(lines), 2)
        self.assertGreater(len(lines[-1].split()), 1)

    def test_single_line_and_empty_unchanged(self):
        self.assertEqual(self.c._wrap_est(["a", "b"], 50, 900, 0.55), ["a b"])
        self.assertEqual(self.c._wrap_est([], 50, 900, 0.55), [])

    def test_cta_card_has_no_orphan(self):
        ev = self.c._cta_card_events("Follow so the next scam doesn't catch you off guard.", "@h", "", "&H00FFDC3D&",
                                     1080, 1920, 92, 1.0, "0:00:03.00")
        text = ev[0].split("}")[-1]
        last = text.strip().split("\\N")[-1]
        self.assertGreater(len(last.split()), 1)


class BadgeShrink(unittest.TestCase):
    def test_numbered_badge_without_hook_shrinks_to_fit(self):
        from cybershorts import captions

        w = 1080
        text = "A VERY LONG SERIES BADGE NAME #12"
        ev = captions._badge_events(text, "#FF3B30", w, 1920, "", 92, 1.6)
        import re
        fs = int(re.search(r"\\fs(\d+)", ev[1]).group(1))
        self.assertLess(fs, int(w * 0.05))
        self.assertLessEqual(captions._est_width(text.upper(), fs, 0.74) + fs + 10, w * 0.9 + 1)


if __name__ == "__main__":
    unittest.main()
