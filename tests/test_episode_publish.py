"""Rejected or skipped drafts never leave a gap in a series: drafts are renumbered at publish."""
import json
import unittest
from unittest import mock

from tests.test_growth_pipeline import Base


class PublishNumber(Base):
    def numbered(self, status="rendered", **kw):
        did = self.draft(status=status, **kw)
        self.apply(did)
        return did

    def set(self, did, **fields):
        self.db.update_draft(self.conn, did, **fields)

    def pub_n(self, did):
        return self.growth.publish_episode(self.conn, did, "Daily Cyber Brief", self.cfg)

    def test_rejected_draft_frees_its_number_for_the_next_publish(self):
        a, b, c = self.numbered(), self.numbered(), self.numbered()  # #1 #2 #3
        self.set(a, status="published")
        self.set(b, status="rejected")
        self.assertEqual(self.db.get_draft(self.conn, c)["episode"], 3)
        self.assertEqual(self.pub_n(c), 2)

    def test_pending_and_failed_drafts_do_not_count(self):
        a, b, c = self.numbered(), self.numbered(), self.numbered()
        self.set(a, status="published")
        self.set(b, status="failed", video_path="/v/b.mp4")
        self.assertEqual(self.pub_n(c), 2)

    def test_publish_order_decides(self):
        a, b = self.numbered(), self.numbered()  # #1 #2, both pending
        self.assertEqual(self.pub_n(b), 1)  # b goes out first: it becomes #1
        self.set(b, status="published", episode=1)
        self.assertEqual(self.pub_n(a), 2)

    def test_never_reuses_a_published_number(self):
        a = self.numbered()
        self.set(a, status="published", episode=7)
        b = self.numbered()
        self.assertEqual(self.pub_n(b), 8)

    def test_breaking_excluded_when_not_numbered(self):
        a = self.numbered()
        self.set(a, status="published")
        self.draft(kind="breaking", status="published")
        b = self.numbered()
        self.assertEqual(self.pub_n(b), 2)

    def test_apply_episode_forced_number(self):
        a = self.numbered()
        out = self.growth.apply_episode(self.cfg, self.conn, a,
                                        json.loads(self.db.get_draft(self.conn, a)["data_json"]), episode=5)
        self.assertEqual(out["episode"], 5)
        self.assertIn("#5", out["youtube_title"])
        self.assertEqual(self.db.get_draft(self.conn, a)["episode"], 5)


class Renumber(Base):
    def make(self, status="rendered", episode=None):
        did = self.draft(status=status)
        data = self.apply(did)
        if episode is not None:
            data = self.growth.apply_episode(self.cfg, self.conn, did, data, episode=episode)
        self.db.update_draft(self.conn, did, data_json=json.dumps(data), video_path="/v/%s.mp4" % did)
        return did

    def test_renumbers_and_rerenders_quietly(self):
        a, b, c = self.make(), self.make(), self.make()
        self.db.update_draft(self.conn, a, status="published")
        self.db.update_draft(self.conn, b, status="rejected")
        calls = []

        def fake_render(cfg, did, fail_on_error=True, *, episode=None, notify=True):
            calls.append((did, episode, notify))
            conn = self.db.connect(cfg)
            row = self.db.get_draft(conn, did)
            data = self.growth.apply_episode(cfg, conn, did, json.loads(row["data_json"]), episode=episode)
            self.db.update_draft(conn, did, data_json=json.dumps(data))
            conn.close()

        with mock.patch.object(self.pipeline, "render_draft", side_effect=fake_render):
            note = self.pipeline.renumber_for_publish(self.cfg, c)
        self.assertEqual(calls, [(c, 2, False)])
        self.assertIn("#3 → #2", note)
        row = self.db.get_draft(self.conn, c)
        self.assertEqual(row["episode"], 2)
        self.assertIn("#2", json.loads(row["data_json"])["youtube_title"])

    def test_nothing_to_do(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="published")
        with mock.patch.object(self.pipeline, "render_draft") as r:
            self.assertEqual(self.pipeline.renumber_for_publish(self.cfg, b), "")
        r.assert_not_called()

    def test_already_uploaded_keeps_number(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="rejected")
        self.db.update_draft(self.conn, b, status="partial", youtube_id="YT")
        with mock.patch.object(self.pipeline, "render_draft") as r:
            self.assertEqual(self.pipeline.renumber_for_publish(self.cfg, b), "")
        r.assert_not_called()

    def test_failed_rerender_restores_old_number(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="rejected")
        before = self.db.get_draft(self.conn, b)

        def boom(cfg, did, fail_on_error=True, *, episode=None, notify=True):
            conn = self.db.connect(cfg)
            self.growth.apply_episode(cfg, conn, did, json.loads(before["data_json"]), episode=episode)
            conn.close()
            raise RuntimeError("ffmpeg died")

        with mock.patch.object(self.pipeline, "render_draft", side_effect=boom):
            with self.assertRaises(RuntimeError):
                self.pipeline.renumber_for_publish(self.cfg, b)
        after = self.db.get_draft(self.conn, b)
        self.assertEqual(after["episode"], before["episode"])
        self.assertEqual(after["data_json"], before["data_json"])
        self.assertEqual(after["status"], "rendered")

    def test_busy_lock(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="rejected")
        with self.pipeline.draft_lock(self.cfg):
            with mock.patch.object(self.pipeline, "render_draft") as r:
                with self.assertRaises(self.pipeline.Busy):
                    self.pipeline.renumber_for_publish(self.cfg, b, lock_timeout=0.2)
        r.assert_not_called()

    def test_reject_note_names_waiting_drafts(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="rejected")
        note = self.pipeline.reject_note(self.cfg, a)
        self.assertIn("#1 is free again", note)
        self.assertIn("draft %s (#2)" % b, note)
        self.assertEqual(self.pipeline.reject_note(self.cfg, b), "")

    def test_warning_uses_publish_rule(self):
        a, b = self.make(), self.make()
        self.db.update_draft(self.conn, a, status="rejected")
        data = json.loads(self.db.get_draft(self.conn, b)["data_json"])
        self.assertIn("#2", self.pipeline._episode_warning(self.cfg, b, data))
        self.db.update_draft(self.conn, a, status="published")
        self.assertEqual(self.pipeline._episode_warning(self.cfg, b, data), "")


class BotFlow(Base):
    """scripts/bot.py: Publish renumbers first; Reject points out waiting drafts."""

    def run_bot(self, data):
        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location("ep_bot_script", Path(__file__).resolve().parents[1]
                                                      / "scripts" / "bot.py")
        bot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bot)
        sent = []

        class StopLoop(BaseException):
            pass

        class FakeTG:
            def __init__(self, *a, **k):
                self.polled = False

            def send_message(self, text, markup=None):
                sent.append((text, markup))

            def __getattr__(self, name):
                return lambda *a, **k: None

            def get_updates(self, offset, timeout=50):
                if self.polled:
                    raise StopLoop
                self.polled = True
                return [{"update_id": 1, "callback_query": {
                    "id": "cb", "data": data,
                    "message": {"message_id": 9, "chat": {"id": 42}, "caption": "x"}}}]

        self.cfg.telegram_bot_token, self.cfg.telegram_chat_id = "tok", "42"
        with mock.patch("cybershorts.config.load", return_value=self.cfg), \
                mock.patch("cybershorts.telegram.Telegram", FakeTG), \
                mock.patch("cybershorts.health.start_heartbeat"), \
                mock.patch("time.sleep"):
            with self.assertRaises(StopLoop):
                bot.main()
        return sent

    def make(self):
        did = self.draft()
        data = self.apply(did)
        self.db.update_draft(self.conn, did, data_json=json.dumps(data), video_path="/v/%s.mp4" % did)
        return did

    def test_publish_renumbers_before_upload(self):
        order = []
        with mock.patch.object(self.pipeline, "renumber_for_publish",
                               side_effect=lambda *a, **k: order.append("renumber") or "🔢 renumbered"), \
                mock.patch.object(self.pipeline, "publish",
                                  side_effect=lambda *a, **k: order.append("publish") or "Draft 1: published"), \
                mock.patch.object(self.pipeline, "tiktok_caption_for", return_value=""):
            sent = self.run_bot("pub:yt:1")
        self.assertEqual(order, ["renumber", "publish"])
        self.assertTrue(any("renumbered" in s for s, _ in sent))

    def test_publish_busy_keeps_buttons_and_does_not_publish(self):
        with mock.patch.object(self.pipeline, "renumber_for_publish", side_effect=self.pipeline.Busy("x")), \
                mock.patch.object(self.pipeline, "publish") as pub:
            sent = self.run_bot("pub:all:1")
        pub.assert_not_called()
        self.assertTrue(any("another draft is rendering" in s for s, _ in sent))
        self.assertTrue(any(m for _, m in sent))  # Publish buttons offered again

    def test_publish_renumber_error_does_not_publish(self):
        with mock.patch.object(self.pipeline, "renumber_for_publish", side_effect=RuntimeError("ffmpeg died")), \
                mock.patch.object(self.pipeline, "publish") as pub:
            sent = self.run_bot("pub:yt:1")
        pub.assert_not_called()
        self.assertTrue(any("was not published" in s for s, _ in sent))

    def test_reject_note(self):
        a = self.make()
        self.make()
        sent = self.run_bot("rej:%s" % a)
        self.assertEqual(self.db.get_draft(self.conn, a)["status"], "rejected")
        self.assertTrue(any("#1 is free again" in s and "(#2)" in s for s, _ in sent))


if __name__ == "__main__":
    unittest.main()
