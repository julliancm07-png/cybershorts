import json
import os
import tempfile
import unittest
from unittest import mock


class Crash(BaseException):
    """Simulates the process dying (not caught by `except Exception`)."""


FORCE_SSL = "https://www.googleapis.com/auth/youtube.force-ssl"


class FakeYT:
    """Records calls; `crash_at` names the step that dies after doing its server-side work."""

    def __init__(self, scope=True):
        self.uploads, self.thumbs, self.caption_inserts, self.comments = [], [], [], []
        self.server_captions = {}
        self.crash_at = None
        self.scope = scope
        self.SCOPE_FORCE_SSL = FORCE_SSL

    def _maybe(self, step):
        if self.crash_at == step:
            self.crash_at = None
            raise Crash(step)

    def upload(self, cfg, video, title, desc, tags=None, **kw):
        self.uploads.append((title, kw))
        self._maybe("upload")
        return "VID1"

    def set_thumbnail(self, cfg, vid, path):
        self.thumbs.append(vid)
        self._maybe("thumbnail")
        return True, "ok"

    def has_scope(self, cfg, scope):
        return self.scope

    def find_caption(self, cfg, vid, name):
        return self.server_captions.get(name)

    def upload_caption(self, cfg, vid, srt, *, language="en", name="English"):
        self.caption_inserts.append((language, name))
        self.server_captions[name] = "CAP1"
        self._maybe("caption")
        return "CAP1", "ok"

    def post_comment(self, cfg, vid, text):
        self.comments.append(text)
        self._maybe("comment")
        return "COM1", "ok"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db, lab_publish, pipeline

        self.db, self.lp, self.pipeline = db, lab_publish, pipeline
        self.cfg = config.load()
        self.cfg.telegram_bot_token = ""
        self.cfg.telegram_chat_id = ""
        self.yt = FakeYT()
        p = mock.patch.multiple("cybershorts.youtube", **{
            n: getattr(self.yt, n) for n in
            ("upload", "set_thumbnail", "has_scope", "find_caption", "upload_caption", "post_comment")})
        p.start()
        self.addCleanup(p.stop)
        self.draft = self.make_draft()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def make_draft(self, **extra):
        data = {"title": "Nmap scan of my lab", "description": "desc", "tags": ["nmap"],
                "first_comment": "What should I scan next?", "chapters": [{"start_seconds": 0, "title": "Intro"}],
                "thumbnail_text": "NMAP", "warnings": [], "flags": [], "duration": 500,
                "edited_duration": 480, "cut_seconds": 20}
        data.update(extra)
        conn = self.db.connect(self.cfg)
        self.db.init(conn)
        i = self.db.create_draft(conn, "lab:1:abc", "rendered", json.dumps(data), kind="lab")
        video = self.cfg.path("videos") / f"draft_{i}.mp4"
        video.write_bytes(b"v")
        self.cfg.path("work", f"draft_{i}_thumb.jpg").write_bytes(b"j")
        self.cfg.path("work", f"draft_{i}.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        self.db.update_draft(conn, i, video_path=str(video))
        conn.close()
        return i

    def row(self):
        conn = self.db.connect(self.cfg)
        try:
            return self.db.get_draft(conn, self.draft)
        finally:
            conn.close()

    def retry_after_crash(self):
        conn = self.db.connect(self.cfg)
        self.db.update_draft(conn, self.draft, status="failed")
        conn.close()
        return self.lp.publish(self.cfg, self.draft)


class PublishTests(Base):
    def test_happy_path_params_and_ids(self):
        out = self.lp.publish(self.cfg, self.draft)
        self.assertIn("published", out)
        title, kw = self.yt.uploads[0]
        self.assertIs(kw["synthetic"], False)
        self.assertEqual(kw["privacy"], self.cfg.get("lab.privacy"))
        self.assertEqual(kw["category_id"], self.cfg.get("lab.category_id"))
        self.assertEqual(kw["language"], self.cfg.get("lab.language"))
        r = self.row()
        self.assertEqual((r["youtube_id"], r["yt_caption_id"], r["yt_comment_id"], r["status"]),
                         ("VID1", "CAP1", "COM1", "published"))

    def test_privacy_config_respected(self):
        self.cfg.raw["lab"]["privacy"] = "unlisted"
        self.lp.publish(self.cfg, self.draft)
        self.assertEqual(self.yt.uploads[0][1]["privacy"], "unlisted")

    def test_republish_after_complete_does_nothing_new(self):
        self.lp.publish(self.cfg, self.draft)
        out = self.lp.publish(self.cfg, self.draft)
        self.assertIn("already uploaded", out)
        self.assertEqual((len(self.yt.uploads), len(self.yt.caption_inserts), len(self.yt.comments)), (1, 1, 1))

    def _crash(self, step):
        self.yt.crash_at = step
        with self.assertRaises(Crash):
            self.lp.publish(self.cfg, self.draft)
        return self.retry_after_crash()

    def test_crash_after_upload_never_reuploads(self):
        # upload dies before its id can be saved: nothing recorded, retry uploads once more (same as recap)
        self.yt.crash_at = "upload"
        with self.assertRaises(Crash):
            self.lp.publish(self.cfg, self.draft)
        self.assertEqual(len(self.yt.uploads), 1)

    def test_crash_after_thumbnail(self):
        self._crash("thumbnail")
        self.assertEqual(len(self.yt.uploads), 1)
        self.assertEqual(len(self.yt.thumbs), 2)  # retried every time
        self.assertEqual((len(self.yt.caption_inserts), len(self.yt.comments)), (1, 1))

    def test_crash_after_caption_insert_never_duplicates(self):
        self._crash("caption")
        self.assertEqual(len(self.yt.uploads), 1)
        self.assertEqual(len(self.yt.caption_inserts), 1)
        self.assertEqual(self.row()["yt_caption_id"], "CAP1")
        self.assertEqual(len(self.yt.comments), 1)

    def test_crash_after_comment_post(self):
        self._crash("comment")
        self.assertEqual((len(self.yt.uploads), len(self.yt.caption_inserts)), (1, 1))
        # comment id was never saved, the crash was inside post_comment: only the comment step reruns
        self.assertLessEqual(len(self.yt.comments), 2)
        self.assertEqual(self.row()["status"], "published")

    def test_comment_not_reposted_once_saved(self):
        self.lp.publish(self.cfg, self.draft)
        self.lp.publish(self.cfg, self.draft)
        self.assertEqual(len(self.yt.comments), 1)

    def test_caption_found_on_server_not_reinserted(self):
        self.yt.server_captions["English"] = "SRV"
        self.lp.publish(self.cfg, self.draft)
        self.assertEqual(self.yt.caption_inserts, [])
        self.assertEqual(self.row()["yt_caption_id"], "SRV")

    def test_missing_scope_note_and_no_insert(self):
        self.yt.scope = False
        out = self.lp.publish(self.cfg, self.draft)
        self.assertIn("force-ssl", out)
        self.assertEqual(self.yt.caption_inserts, [])
        self.assertIn("published", out)

    def test_comment_disabled(self):
        self.cfg.raw["lab"]["first_comment"] = False
        self.lp.publish(self.cfg, self.draft)
        self.assertEqual(self.yt.comments, [])

    def test_upload_failure_marks_failed_without_followups(self):
        with mock.patch("cybershorts.youtube.upload", side_effect=RuntimeError("boom")):
            out = self.lp.publish(self.cfg, self.draft)
        self.assertIn("failed", out)
        self.assertEqual(self.row()["status"], "failed")
        self.assertEqual((self.yt.thumbs, self.yt.comments), ([], []))

    def test_never_touches_tiktok(self):
        with mock.patch("cybershorts.tiktok.upload", create=True) as tt, \
                mock.patch("cybershorts.tiktok.upload_draft", create=True) as tt2:
            self.lp.publish(self.cfg, self.draft)
        tt.assert_not_called()
        tt2.assert_not_called()

    def test_pipeline_dispatch_and_regular_unaffected(self):
        with mock.patch.object(self.lp, "publish", return_value="LABOK") as m:
            self.assertEqual(self.pipeline.publish(self.cfg, self.draft, {"yt"}), "LABOK")
        m.assert_called_once_with(self.cfg, self.draft)

    def test_short_error_scrubs_nextcloud_password(self):
        self.cfg.nextcloud_app_password = "abcd-efgh-ijkl"
        msg = self.pipeline._short_error(self.cfg, RuntimeError("auth abcd-efgh-ijkl failed"))
        self.assertNotIn("abcd-efgh-ijkl", msg)


class CaptionTests(Base):
    def test_basic_and_escaping(self):
        cap = self.lp.lab_caption({"title": "A <b> & B", "edited_duration": 480, "cut_seconds": 75}, 7)
        self.assertIn("🧪 Lab walkthrough #7", cap)
        self.assertIn("A &lt;b&gt; &amp; B", cap)
        self.assertIn("cut 01:15", cap)

    def test_limit_and_trimming_order(self):
        from cybershorts import lab_safety

        chapters = [{"start_seconds": i * 30, "title": f"Chapter number {i} with words"} for i in range(40)]
        flags = [{"t": i, "kind": "password", "text": "hu…"} for i in range(12)]
        data = {"title": "T" * 100, "edited_duration": 600, "cut_seconds": 30, "chapters": chapters,
                "warnings": ["⚠️ codec odd", "⚠️ unverified name X"], "flags": flags,
                "source_note": "⚠️ source is HEVC", "thumbnail_text": "NMAP"}
        cap = self.lp.lab_caption(data, 3)
        self.assertLessEqual(len(cap), 1024)
        self.assertIn(lab_safety.SCRUB_REMINDER, cap)
        self.assertIn("+8 more", cap)  # 14 flag lines, 6 shown
        self.assertIn("🖼 NMAP", cap)
        self.assertIn("more", cap)

    def test_chapters_cut_before_flags(self):
        flags = [{"t": i, "kind": "password", "text": "hu…"} for i in range(3)]
        chapters = [{"start_seconds": i * 30, "title": "Chapter title that is rather long" * 2} for i in range(30)]
        cap = self.lp.lab_caption({"title": "T", "chapters": chapters, "flags": flags}, 1)
        self.assertLessEqual(len(cap), 1024)
        self.assertEqual(cap.count("⚠️"), 3)  # all flags survive while chapters were trimmed
        self.assertIn("… +", cap)

    def test_extreme_input_keeps_scrub_line(self):
        from cybershorts import lab_safety

        data = {"title": "<" * 300, "chapters": [], "source_note": "<" * 500,
                "warnings": ["⚠️ " + "&" * 200] * 10, "flags": []}
        cap = self.lp.lab_caption(data, 1)
        self.assertLessEqual(len(cap), 1024)
        self.assertIn(lab_safety.SCRUB_REMINDER, cap)


class ReviewTests(Base):
    def test_followup_when_flags_cut_and_caption_passed(self):
        flags = [{"t": i, "kind": "password", "text": "hu…"} for i in range(9)]
        data = {"title": "T", "flags": flags}
        tg = mock.Mock()
        tg.send_video.return_value = {"message_id": 5}
        prev = self.cfg.path("work", "p.mp4")
        prev.write_bytes(b"x")
        with mock.patch.object(self.pipeline, "_telegram", return_value=tg):
            mid = self.lp.send_review(self.cfg, self.draft, data, prev, None, "full.mp4")
        self.assertEqual(mid, 5)
        self.assertIn("🧪 Lab walkthrough", tg.send_video.call_args.args[1])
        follow = tg.send_message.call_args.args[0]
        self.assertEqual(follow.count("⚠️"), 9)

    def test_no_followup_when_all_shown(self):
        tg = mock.Mock()
        tg.send_message.return_value = {"message_id": 1}
        with mock.patch.object(self.pipeline, "_telegram", return_value=tg):
            self.lp.send_review(self.cfg, self.draft, {"title": "T", "flags": []}, None, None, "f.mp4")
        self.assertEqual(tg.send_message.call_count, 1)

    def test_recap_send_review_default_unchanged(self):
        from cybershorts import recap_publish

        tg = mock.Mock()
        tg.send_message.return_value = {"message_id": 2}
        with mock.patch.object(self.pipeline, "_telegram", return_value=tg):
            recap_publish.send_review(self.cfg, 1, {"youtube_title": "WEEKLY"}, None, None, "f")
        self.assertIn("Weekly recap #1", tg.send_message.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
