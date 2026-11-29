"""lab.py orchestration: poll/process/run with network, ffmpeg, whisper, LLM and Telegram mocked."""
import importlib
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

T0 = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)
SILENCE = ("[silencedetect @ 0x1] silence_start: 20.0\n"
           "[silencedetect @ 0x1] silence_end: 25.0 | silence_duration: 5.0\n")
FREEZE = ("[freezedetect @ 0x2] lavfi.freezedetect.freeze_start: 19.0\n"
          "[freezedetect @ 0x2] lavfi.freezedetect.freeze_end: 26.0\n")
LOUDNORM = json.dumps({"input_i": "-24.0", "input_tp": "-3.0", "input_lra": "5.0", "input_thresh": "-34.0",
                       "output_i": "-16.0", "output_tp": "-1.5", "output_lra": "4.0",
                       "output_thresh": "-26.0", "normalization_type": "dynamic", "target_offset": "0.2"})
SEGMENTS = [{"start": 0.5, "end": 4.0, "text": "Today we scan my lab VM with nmap.",
             "words": [{"start": 0.5, "end": 1.0, "word": "Today"}, {"start": 1.0, "end": 4.0, "word": "we"}]}]


class Base(unittest.TestCase):
    NAME = "proxmox-setup.mp4"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db, lab, lab_edit, lab_meta, lab_source, pipeline

        importlib.reload(config)
        self.config, self.db, self.lab = config, db, lab
        self.lab_edit, self.lab_meta, self.ls, self.pipeline = lab_edit, lab_meta, lab_source, pipeline
        self.cfg = config.load()
        self.cfg.nextcloud_url = "https://cloud.home.lan"
        self.cfg.nextcloud_user = "jules"
        self.cfg.nextcloud_app_password = "pw-secret-123"
        self.cfg.telegram_bot_token = ""
        self.clock = T0
        self.notes, self.reviews = [], []
        self.size = 5_000_000
        self.etag = "etag0123456789abcdef"
        self.listing_error = None
        self.probe = lab_edit.Probe(duration=60.0, width=1920, height=1080, fps=30.0, vcodec="h264",
                                    has_audio=True, a_index=1, a_start=0.0, v_start=0.0)
        self.segments = SEGMENTS
        self.ff_calls = []
        conn = db.connect(self.cfg)
        db.init(conn)
        conn.close()
        self._patch()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    # --- mocks
    def remote(self):
        return [self.ls.RemoteFile(self.NAME, self.size, self.etag, "Fri, 20 Nov 2026 11:00:00 GMT", "42",
                                   "video/mp4")]

    def _propfind(self, cfg, session=None):
        if self.listing_error:
            raise self.listing_error
        return self.remote()

    def _download(self, cfg, rf, dest, *, max_bytes, session=None):
        Path(dest).write_bytes(b"video")
        return Path(dest)

    def _run_ff(self, argv, *, timeout, what, cwd=None, stderr=False):
        self.ff_calls.append(what)
        out = argv[-1]
        if out != "-" and not str(out).startswith("-"):
            Path(out).write_bytes(b"x")
        joined = " ".join(map(str, argv))
        if "print_format=json" in joined:
            return LOUDNORM if stderr else ""
        if "silencedetect" in joined:
            return SILENCE
        if "freezedetect" in joined:
            return FREEZE
        return ""

    def _render_final(self, cfg, src, probe, ranges, audio, out, **kw):
        Path(out).write_bytes(b"final")
        return Path(out)

    def _thumb(self, cfg, final, at, text, work, out):
        Path(out).write_bytes(b"jpg")
        return Path(out)

    def _preview(self, cfg, src, out, dur):
        Path(out).write_bytes(b"prev")
        return Path(out)

    def _send_review(self, cfg, draft_id, data, preview, thumb, full):
        self.reviews.append((draft_id, data, preview, thumb, full))
        return 777

    def _patch(self):
        lab = self.lab
        p = mock.patch
        p.object(lab.lab_source, "propfind", self._propfind).start()
        p.object(lab.lab_source, "download", self._download).start()
        p.object(lab.lab_edit, "probe", lambda path, cfg=None: self.probe).start()
        p.object(lab.lab_edit, "run_ff", self._run_ff).start()
        p.object(lab.lab_edit, "kit_audio", lambda cfg: {"theme": None, "sting": None, "bed": None}).start()
        p.object(lab.lab_captions, "transcribe", lambda cfg, wav: self.segments).start()
        p.object(lab.lab_meta, "write_meta", lambda cfg, segs, dur, **kw: self.lab_meta.fallback_meta(
            cfg, kw["name"], edited_dur=dur, intro_s=kw["intro_s"])).start()
        p.object(lab.lab_render, "render_final", self._render_final).start()
        p.object(lab.lab_render, "render_thumbnail", self._thumb).start()
        p.object(lab.lab_render, "render_preview", self._preview).start()
        p.object(lab.lab_publish, "send_review", self._send_review).start()
        p.object(lab.pipeline, "_notify", lambda cfg, text: self.notes.append(text)).start()
        p.object(lab, "_now", lambda: self.clock).start()
        self.real_next_elapse = lab._next_elapse
        p.object(lab, "_next_elapse", lambda unit, now: None).start()   # no real systemctl in tests

    # --- helpers
    def conn(self):
        c = self.db.connect(self.cfg)
        self.addCleanup(c.close)
        return c

    def make_ready(self):
        """Two polls, the second past the settle time -> the file is 'ready'."""
        self.lab.poll_once(self.cfg)
        self.clock += timedelta(seconds=400)
        res = self.lab.poll_once(self.cfg)
        self.assertEqual(len(res.ready), 1)
        return res.ready[0]

    def file(self, fid=1):
        return self.db.lab_file_get(self.conn(), fid)

    def work_left(self):
        return sorted(p.name for p in self.cfg.path("work").glob("lab_*"))


class E2ETests(Base):
    def test_poll_twice_then_process_creates_lab_draft(self):
        fid = self.make_ready()
        self.assertTrue(any("found proxmox-setup.mp4" in n for n in self.notes))
        self.assertEqual(self.file(fid)["status"], "ready")

        draft_id = self.lab.process_next(self.cfg)
        self.assertIsNotNone(draft_id)

        d = self.db.get_draft(self.conn(), draft_id)
        self.assertEqual(d["kind"], "lab")
        self.assertEqual(d["status"], "rendered")
        self.assertEqual(d["story_url"], f"lab:{fid}:{self.etag[:12]}")
        self.assertEqual(d["tg_message_id"], 777)
        self.assertEqual(Path(d["video_path"]), self.cfg.path("videos", f"draft_{draft_id}.mp4"))
        self.assertTrue(Path(d["video_path"]).exists())
        work = self.cfg.path("work")
        self.assertTrue((work / f"draft_{draft_id}_thumb.jpg").exists())
        self.assertTrue((work / f"draft_{draft_id}.srt").exists())
        self.assertTrue((work / f"draft_{draft_id}_preview.mp4").exists())
        self.assertEqual(self.work_left(), [])   # download and temps are gone

        data = json.loads(d["data_json"])
        for key in ("title", "description", "tags", "first_comment", "chapters", "thumbnail_text", "warnings",
                    "flags", "duration", "edited_duration", "cut_seconds", "source_note"):
            self.assertIn(key, data)
        # silence 20-25 s is a still window too -> cut; edited = 60 - cut
        self.assertGreater(data["cut_seconds"], 3)
        self.assertAlmostEqual(data["edited_duration"], 60 - data["cut_seconds"], delta=0.5)
        self.assertAlmostEqual(data["duration"], data["edited_duration"] + 3 + 12, delta=0.2)

        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.reviews[0][0], draft_id)
        self.assertTrue(any("processing proxmox-setup.mp4" in n for n in self.notes))

        row = self.file(fid)
        self.assertEqual((row["status"], row["processed_etag"], row["draft_id"]), ("done", self.etag, draft_id))
        self.assertEqual(row["attempts"], 1)

    def test_run_polls_and_processes_once(self):
        self.make_ready()
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "done")
        conn = self.conn()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM drafts WHERE kind='lab'").fetchone()[0], 1)
        # a second run has nothing to do and makes no second draft
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM drafts WHERE kind='lab'").fetchone()[0], 1)

    def test_at_most_one_job_per_run(self):
        self.make_ready()
        conn = self.conn()
        self.db.lab_file_insert(conn, path="second.mp4", etag="e2", size=5, status="ready", first_seen="2026-11-21",
                                stable_polls=2, changed_at="2026-11-20T10:00:00")
        with mock.patch.object(self.ls, "propfind", lambda cfg, session=None: self.remote() + [
                self.ls.RemoteFile("second.mp4", 5, "e2", "", "9", "video/mp4")]):
            self.lab.run(self.cfg)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0], 1)
        self.assertEqual(self.db.lab_file_by_path(conn, "second.mp4")["status"], "ready")

    def test_source_codec_note(self):
        self.probe.vcodec = "hevc"
        self.make_ready()
        did = self.lab.process_next(self.cfg)
        self.assertIn("hevc", json.loads(self.db.get_draft(self.conn(), did)["data_json"])["source_note"])

    def test_safety_flags_in_data(self):
        self.segments = [{"start": 1.0, "end": 3.0, "text": "my password is hunter22abc", "words": []}]
        self.make_ready()
        did = self.lab.process_next(self.cfg)
        data = json.loads(self.db.get_draft(self.conn(), did)["data_json"])
        self.assertTrue(data["flags"])
        self.assertNotIn("hunter22abc", json.dumps(data["flags"]))


class RejectTests(Base):
    def assert_rejected(self, fragment):
        self.assertIsNone(self.lab.process_next(self.cfg))
        row = self.file()
        self.assertEqual(row["status"], "rejected")
        self.assertIn(fragment, row["error"])
        self.assertTrue(any("rejected" in n and fragment in n for n in self.notes), self.notes)
        self.assertEqual(self.db.get_draft(self.conn(), 1), None)
        self.assertEqual(self.reviews, [])
        self.assertEqual(self.work_left(), [])

    def test_too_long(self):
        self.probe.duration = 25 * 60.0
        self.make_ready()
        self.assert_rejected("minute limit")

    def test_no_audio(self):
        self.probe.has_audio = False
        self.make_ready()
        self.assert_rejected("no audio")

    def test_low_disk(self):
        self.make_ready()
        with mock.patch.object(self.ls, "free_space_ok", lambda cfg, size: False):
            self.assert_rejected("free disk space")

    def test_too_big(self):
        self.size = 5000 * 1024 * 1024
        self.make_ready()
        self.assert_rejected("limit")

    def test_no_speech(self):
        self.segments = []
        self.make_ready()
        self.assert_rejected("no speech")

    def test_remote_changed_requeues(self):
        self.make_ready()
        self.etag = "changed-etag-000000"
        self.size += 10
        self.assertIsNone(self.lab.process_next(self.cfg))
        row = self.file()
        self.assertEqual((row["status"], row["stable_polls"]), ("seen", 0))
        self.assertEqual(row["etag"], "changed-etag-000000")
        self.assertEqual(self.reviews, [])

    def test_failure_marks_failed_and_notes(self):
        self.make_ready()
        err = RuntimeError("ffmpeg exploded pw-secret-123")
        with mock.patch.object(self.lab.lab_captions, "transcribe", side_effect=err):
            self.assertIsNone(self.lab.process_next(self.cfg))
        row = self.file()
        self.assertEqual(row["status"], "failed")
        self.assertNotIn("pw-secret-123", row["error"])
        self.assertTrue(any("failed" in n and "/lab redo" in n for n in self.notes))
        self.assertTrue(all("pw-secret-123" not in n for n in self.notes))
        self.assertEqual(self.work_left(), [])

    def test_run_exits_1_on_failure(self):
        self.make_ready()
        with mock.patch.object(self.lab.lab_captions, "transcribe", side_effect=RuntimeError("boom")):
            self.assertEqual(self.lab.run(self.cfg), 1)

    def test_sigterm_marks_failed_and_is_not_requeued(self):
        self.make_ready()
        with mock.patch.object(self.lab.lab_captions, "transcribe", side_effect=SystemExit(143)):
            with self.assertRaises(SystemExit):
                self.lab.process_next(self.cfg)
        row = self.file()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], "stopped (timeout or shutdown) \u2014 /lab redo to retry")
        self.assertTrue(any("/lab redo 1" in n for n in self.notes), self.notes)
        self.assertEqual(self.work_left(), [])
        # the next run leaves it alone
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "failed")

    def test_download_dropped_connection_requeues(self):
        self.make_ready()
        err = self.ls.NextcloudError("Nextcloud unreachable (connection failed or timed out)", "unreachable")
        with mock.patch.object(self.lab.lab_source, "download", side_effect=err):
            self.assertEqual(self.lab.run(self.cfg), 0)
        row = self.file()
        self.assertEqual((row["status"], row["attempts"]), ("ready", 1))
        self.assertFalse(any("failed" in n for n in self.notes), self.notes)
        # the retry works
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "done")

    def test_download_http_5xx_requeues_but_4xx_fails(self):
        self.make_ready()
        err = self.ls.NextcloudError("Nextcloud returned HTTP 503", "http", 503)
        with mock.patch.object(self.lab.lab_source, "download", side_effect=err):
            self.lab.process_next(self.cfg)
        self.assertEqual(self.file()["status"], "ready")
        err = self.ls.NextcloudError("Nextcloud folder not found (404)", "notfound", 404)
        with mock.patch.object(self.lab.lab_source, "download", side_effect=err):
            self.lab.process_next(self.cfg)
        self.assertEqual(self.file()["status"], "failed")

    def test_download_requeue_is_capped_at_two_attempts(self):
        self.make_ready()
        err = self.ls.NextcloudError("Nextcloud unreachable (connection failed or timed out)", "unreachable")
        with mock.patch.object(self.lab.lab_source, "download", side_effect=err):
            self.lab.process_next(self.cfg)
            self.assertEqual(self.file()["status"], "ready")
            self.lab.process_next(self.cfg)
        row = self.file()
        self.assertEqual((row["status"], row["attempts"]), ("failed", 2))
        self.assertTrue(any("/lab redo" in n for n in self.notes))


class StaleTests(Base):
    def test_stale_processing_recovered_and_processed(self):
        fid = self.make_ready()
        conn = self.conn()
        self.db.lab_file_update(conn, fid, status="processing", attempts=1)
        did = self.lab.process_next(self.cfg)
        self.assertIsNotNone(did)
        self.assertEqual(self.file(fid)["status"], "done")
        self.assertEqual(self.file(fid)["attempts"], 2)

    def test_stale_after_two_attempts_fails_with_note(self):
        fid = self.make_ready()
        self.db.lab_file_update(self.conn(), fid, status="processing", attempts=2)
        self.assertIsNone(self.lab.process_next(self.cfg))
        self.assertEqual(self.file(fid)["status"], "failed")
        self.assertTrue(any("interrupted" in n for n in self.notes))


class RunTests(Base):
    def test_busy_exits_0_and_processes_nothing(self):
        self.make_ready()
        with self.pipeline.draft_lock(self.cfg, blocking=False):
            self.assertEqual(self.lab.run(self.cfg), 0)   # same process, other fd: flock conflicts
        self.assertEqual(self.file()["status"], "ready")
        self.assertEqual(self.reviews, [])

    def test_not_configured_is_inert(self):
        self.cfg.nextcloud_app_password = ""
        called = []
        self.lab.lab_source.propfind = lambda *a, **k: called.append(1) or []
        req = self.cfg.path("lab.request")
        req.write_text("x")
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(called, [])
        self.assertFalse(req.exists())   # inert, but the request file never lingers (it re-triggers the path unit)
        self.assertIn("not configured", self.lab.status_text(self.cfg))

    def test_disabled_is_inert(self):
        self.cfg.raw.setdefault("lab", {})["enabled"] = False
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.notes, [])

    def test_request_file_deleted_at_start(self):
        req = self.cfg.path("lab.request")
        req.write_text("x")
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertFalse(req.exists())

    def test_auth_backoff(self):
        NE = self.ls.NextcloudError
        self.listing_error = NE("Nextcloud rejected the login (401); check the app password", "auth", 401)
        self.assertEqual(self.lab.run(self.cfg), 1)
        until = self.db.kv_get(self.conn(), "lab_auth_backoff_until")
        self.assertTrue(until)
        self.assertTrue(any("rejected the login" in n for n in self.notes))
        n_notes = len(self.notes)

        calls = []
        self.listing_error = None
        orig = self._propfind
        with mock.patch.object(self.ls, "propfind", lambda cfg, session=None: calls.append(1) or orig(cfg)):
            self.clock += timedelta(hours=1)
            self.assertEqual(self.lab.run(self.cfg), 0)      # timer run: skipped
            self.assertEqual(calls, [])
            self.assertEqual(len(self.notes), n_notes)
            self.clock += timedelta(hours=1)
            self.assertEqual(self.lab.run(self.cfg, on_demand=True), 0)   # /lab check bypasses
            self.assertEqual(len(calls), 1)
            self.assertFalse(self.db.kv_get(self.conn(), "lab_auth_backoff_until"))   # success clears it
            # the backoff expires after 6 h for timer runs
            self.db.kv_set(self.conn(), "lab_auth_backoff_until",
                           (self.clock + timedelta(hours=6)).isoformat(timespec="seconds"))
            self.clock += timedelta(hours=6, minutes=1)
            self.lab.run(self.cfg)
            self.assertGreaterEqual(len(calls), 2)   # polled again (a ready file adds a confirm listing)

    def test_request_file_bypasses_backoff(self):
        self.db.kv_set(self.conn(), "lab_auth_backoff_until",
                       (self.clock + timedelta(hours=5)).isoformat(timespec="seconds"))
        calls = []
        orig = self._propfind
        with mock.patch.object(self.ls, "propfind", lambda cfg, session=None: calls.append(1) or orig(cfg)):
            self.cfg.path("lab.request").write_text("x")
            self.lab.run(self.cfg)
        self.assertEqual(len(calls), 1)

    def test_unreachable_alert_threshold(self):
        NE = self.ls.NextcloudError
        self.listing_error = NE("Cannot reach Nextcloud", "unreachable")
        threshold = int(self.cfg.get("lab.poll_alert_after", 4))
        codes = [self.lab.run(self.cfg) for _ in range(threshold + 1)]
        self.assertEqual(codes[:threshold - 1], [0] * (threshold - 1))
        self.assertEqual(codes[threshold - 1:], [1, 1])
        self.assertEqual(sum("unreachable" in n for n in self.notes), 1)   # one Telegram alert
        self.assertEqual(self.db.kv_get(self.conn(), "lab_poll_failures"), str(threshold + 1))
        self.listing_error = None
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.db.kv_get(self.conn(), "lab_poll_failures"), "0")

    def test_other_poll_error_notes_once(self):
        NE = self.ls.NextcloudError
        self.listing_error = NE("Folder not found", "notfound", 404)
        self.assertEqual(self.lab.run(self.cfg), 1)
        self.assertEqual(self.lab.run(self.cfg), 1)
        self.assertEqual(sum("Folder not found" in n for n in self.notes), 1)


class StatusRedoTests(Base):
    def test_status_and_redo(self):
        fid = self.make_ready()
        self.lab.process_next(self.cfg)
        self.assertIn("done", self.lab.status_text(self.cfg))
        self.assertIn("proxmox-setup.mp4", self.lab.status_text(self.cfg))
        self.assertTrue(self.lab.redo(self.cfg, "last").startswith("Requeued"))
        self.assertEqual(self.file(fid)["status"], "seen")
        self.assertTrue(self.lab.redo(self.cfg, "999").startswith("No such"))


class BotTests(Base):
    """/lab routing in scripts/bot.py: drive the real main loop with one scripted update."""

    def _run_bot(self, text):
        import importlib.util

        spec = importlib.util.spec_from_file_location("lab_bot_script", Path(__file__).resolve().parents[1]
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
                sent.append(text)

            def get_updates(self, offset, timeout=50):
                if self.polled:
                    raise StopLoop
                self.polled = True
                return [{"update_id": 1, "message": {"chat": {"id": 42}, "text": text}}]

        self.cfg.telegram_bot_token = "tok"
        self.cfg.telegram_chat_id = "42"
        threads = []
        real_thread = __import__("threading").Thread

        class T(real_thread):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                threads.append(self)

        with mock.patch("cybershorts.config.load", return_value=self.cfg), \
                mock.patch("cybershorts.telegram.Telegram", FakeTG), \
                mock.patch("cybershorts.health.start_heartbeat"), \
                mock.patch("threading.Thread", T), \
                mock.patch("subprocess.Popen") as popen, \
                mock.patch("time.sleep"):
            with self.assertRaises(StopLoop):
                bot.main()
        for t in threads:
            t.join(5)
        self.assertFalse(popen.called)   # the path unit runs the job; the bot never spawns it
        return sent

    def test_check_creates_request_file(self):
        req = self.cfg.path("lab.request")
        self.assertFalse(req.exists())
        sent = self._run_bot("/lab check")
        self.assertTrue(req.exists())
        self.assertTrue(any("Checking" in s for s in sent))

    def test_check_not_configured(self):
        self.cfg.nextcloud_user = ""
        sent = self._run_bot("/lab check")
        self.assertFalse(self.cfg.path("lab.request").exists())
        self.assertTrue(any("not configured" in s for s in sent))

    def test_redo_requeues_and_requests(self):
        self.make_ready()
        self.lab.process_next(self.cfg)
        sent = self._run_bot("/lab redo")
        self.assertEqual(self.file()["status"], "seen")
        self.assertTrue(self.cfg.path("lab.request").exists())
        self.assertTrue(any("Requeued" in s for s in sent))

    def test_status(self):
        sent = self._run_bot("/lab")
        self.assertTrue(any("Lab share" in s for s in sent))

    def test_ideas_runs_in_background(self):
        with mock.patch("cybershorts.lab_ideas.run") as run:
            sent = self._run_bot("/lab ideas")
        run.assert_called_once()
        self.assertTrue(run.call_args.kwargs.get("force"))
        self.assertTrue(any("ideas" in s.lower() for s in sent))

    def test_start_lists_lab(self):
        self.assertTrue(any("/lab" in s for s in self._run_bot("/start")))

    def test_retry_offer_for_lab_uses_recap_keyboard(self):
        src = (Path(__file__).resolve().parents[1] / "scripts" / "bot.py").read_text()
        self.assertEqual(len(re.findall(r'in \("recap", "lab"\)', src)), 3)

class CaptionSafetyTests(Base):
    def srt(self):
        did = self.lab.process_next(self.cfg)
        self.assertIsNotNone(did)
        return self.cfg.path("work", f"draft_{did}.srt").read_text(encoding="utf-8")

    def test_spoken_secrets_never_reach_the_srt(self):
        self.segments = [
            {"start": 0.5, "end": 3.0, "text": "First we log in", "words": [
                {"start": 0.5, "end": 1.0, "word": "First"}, {"start": 1.0, "end": 2.0, "word": "we"},
                {"start": 2.0, "end": 3.0, "word": "log"}, {"start": 3.0, "end": 3.2, "word": "in"}]},
            {"start": 4.0, "end": 7.0, "text": "my password is hunter22abc ok", "words": [
                {"start": 4.0, "end": 4.5, "word": "my"}, {"start": 4.5, "end": 5.0, "word": "password"},
                {"start": 5.0, "end": 5.5, "word": "is"}, {"start": 5.5, "end": 6.5, "word": "hunter22abc"},
                {"start": 6.5, "end": 7.0, "word": "ok"}]},
            {"start": 8.0, "end": 11.0, "text": "then connect to 8.8.8.8 and mail bob@acme-corp.net or call 207-555-0142",
             "words": []},
            {"start": 12.0, "end": 14.0, "text": "the lab VM is at 192.168.0.50", "words": []},
        ]
        self.make_ready()
        srt = self.srt()
        for leak in ("hunter22abc", "8.8.8.8", "bob@acme-corp.net", "555-0142", "207-555"):
            self.assertNotIn(leak, srt)
        self.assertIn("First we log in", srt.replace("\n", " "))
        self.assertIn("192.168.0.50", srt)   # private addresses are fine
        self.assertIn("[removed]", srt)

    def test_scrub_segments_spreads_scrubbed_words_over_the_span(self):
        segs = [{"start": 10.0, "end": 14.0, "text": "my password is hunter22abc",
                 "words": [{"start": 10.0, "end": 11.0, "word": "my"}]},
                {"start": 20.0, "end": 21.0, "text": "plain words", "words": [{"start": 20, "end": 21, "word": "plain"}]}]
        out = self.lab.scrub_segments(self.cfg, segs)
        self.assertNotIn("hunter22abc", json.dumps(out))
        ws = out[0]["words"]
        self.assertEqual(" ".join(w["word"] for w in ws), out[0]["text"])
        self.assertAlmostEqual(ws[0]["start"], 10.0)
        self.assertAlmostEqual(ws[-1]["end"], 14.0)
        for a, b in zip(ws, ws[1:]):
            self.assertAlmostEqual(a["end"], b["start"])
        self.assertIs(out[1], segs[1])   # untouched segments pass through as they are
        self.assertIn("hunter22abc", segs[0]["text"])   # the input is not modified

    def test_flags_still_see_the_raw_transcript_and_are_shifted_by_the_intro(self):
        self.segments = [{"start": 5.0, "end": 8.0, "text": "my password is hunter22abc", "words": []}]
        self.make_ready()
        did = self.lab.process_next(self.cfg)
        data = json.loads(self.db.get_draft(self.conn(), did)["data_json"])
        self.assertTrue(data["flags"])
        intro_s, _ = self.lab_edit.edit_seconds(self.cfg)
        self.assertEqual(intro_s, 3.0)
        self.assertEqual([f["t"] for f in data["flags"]], [5.0 + intro_s] * len(data["flags"]))


class ExtensionTests(Base):
    def run_named(self, name):
        self.NAME = name
        self.cfg.raw["lab"]["extensions"] = []   # no allow-list: the shape check must still apply
        self.make_ready()
        self.assertIsNone(self.lab.process_next(self.cfg))
        row = self.file()
        self.assertEqual(row["status"], "rejected")
        self.assertIn("unsupported file type", row["error"])
        self.assertEqual(self.work_left(), [])

    def test_odd_extensions_rejected_even_without_allow_list(self):
        self.run_named("clip.mp4 --evil")

    def test_extension_too_long(self):
        self.run_named("clip.abcdefg")

    def test_no_extension(self):
        self.run_named("clip")

    def test_normal_extension_still_works_without_allow_list(self):
        self.cfg.raw["lab"]["extensions"] = []
        self.make_ready()
        self.assertIsNotNone(self.lab.process_next(self.cfg))


class QuietWindowTests(Base):
    def test_waits_when_the_draft_timer_is_close(self):
        self.make_ready()
        with mock.patch.object(self.lab, "_next_elapse", lambda unit, now:
                               now + timedelta(minutes=75) if unit == "cybershorts-draft.timer" else None):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "ready")
        self.assertEqual(self.reviews, [])
        self.assertFalse(any("processing" in n for n in self.notes))

    def test_waits_when_the_recap_timer_is_close(self):
        self.make_ready()
        with mock.patch.object(self.lab, "_next_elapse", lambda unit, now:
                               now + timedelta(minutes=119) if unit == "cybershorts-recap.timer" else None):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "ready")

    def test_runs_when_the_timers_are_far_off_or_unknown(self):
        self.make_ready()
        far = lambda unit, now: now + timedelta(minutes=121)  # noqa: E731
        with mock.patch.object(self.lab, "_next_elapse", far):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "done")

    def test_window_is_configurable_and_zero_disables(self):
        self.make_ready()
        close = lambda unit, now: now + timedelta(minutes=30)  # noqa: E731
        self.cfg.raw["lab"]["quiet_before_jobs_minutes"] = 0
        with mock.patch.object(self.lab, "_next_elapse", close):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "done")

    def test_on_demand_notifies_that_it_waits(self):
        self.make_ready()
        with mock.patch.object(self.lab, "_next_elapse", lambda unit, now: now + timedelta(minutes=10)):
            self.assertEqual(self.lab.run(self.cfg, on_demand=True), 0)
        self.assertEqual(self.file()["status"], "ready")
        self.assertTrue(any("waiting until after the scheduled draft" in n for n in self.notes), self.notes)

    def test_scheduled_run_is_silent_when_waiting(self):
        self.make_ready()
        self.notes.clear()
        with mock.patch.object(self.lab, "_next_elapse", lambda unit, now: now + timedelta(minutes=10)):
            self.lab.run(self.cfg)
        self.assertFalse(any("waiting" in n for n in self.notes), self.notes)

    # --- systemctl output handling (the real _next_elapse with subprocess mocked)
    def real(self, stdout=None, exc=None, returncode=0):
        def fake(argv, **kw):
            self.sysctl_calls.append(argv)
            if exc:
                raise exc
            return mock.Mock(returncode=returncode, stdout=stdout, stderr="")
        self.sysctl_calls = []
        with mock.patch.object(self.lab.subprocess, "run", side_effect=fake):
            return self.real_next_elapse("cybershorts-draft.timer", T0)

    def test_systemctl_command_and_utc_output(self):
        got = self.real("Fri 2026-11-20 13:15:00 UTC\n")
        self.assertEqual(self.sysctl_calls[0], ["systemctl", "show", "cybershorts-draft.timer", "-p",
                                                "NextElapseUSecRealtime", "--value"])
        self.assertEqual(got, datetime(2026, 11, 20, 13, 15, tzinfo=timezone.utc))

    def test_systemctl_local_zone_abbreviation_is_parsed(self):
        got = self.real("Mon 2026-11-30 08:15:00 EST")
        self.assertIsNotNone(got)
        self.assertIsNotNone(got.tzinfo)
        self.assertEqual((got.year, got.month, got.day, got.hour, got.minute), (2026, 11, 30, 8, 15))

    def test_systemctl_numeric_offset_and_epoch(self):
        got = self.real("Fri 2026-11-20 08:15:00 -0500")
        self.assertEqual(got.astimezone(timezone.utc), datetime(2026, 11, 20, 13, 15, tzinfo=timezone.utc))
        self.assertEqual(self.real("1795000000000000"), datetime.fromtimestamp(1795000000, tz=timezone.utc))

    def test_fails_open(self):
        self.assertIsNone(self.real(exc=FileNotFoundError("systemctl")))
        self.assertIsNone(self.real(exc=subprocess_timeout()))
        self.assertIsNone(self.real("", returncode=1))
        self.assertIsNone(self.real(""))
        self.assertIsNone(self.real("n/a"))
        self.assertIsNone(self.real("soon-ish"))
        self.assertIsNone(self.real("Fri 2026-13-45 99:99:99 UTC"))

    def test_run_processes_when_systemctl_is_missing(self):
        self.make_ready()
        with mock.patch.object(self.lab.subprocess, "run", side_effect=FileNotFoundError("systemctl")), \
                mock.patch.object(self.lab, "_next_elapse", self.real_next_elapse):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "done")

    def test_run_waits_using_real_parser_end_to_end(self):
        self.make_ready()
        out = {"cybershorts-draft.timer": "", "cybershorts-recap.timer": "Fri 2026-11-20 13:30:00 UTC"}
        fake = lambda argv, **kw: mock.Mock(returncode=0, stdout=out[argv[2]], stderr="")  # noqa: E731
        with mock.patch.object(self.lab.subprocess, "run", side_effect=fake), \
                mock.patch.object(self.lab, "_next_elapse", self.real_next_elapse):
            self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertEqual(self.file()["status"], "ready")


def subprocess_timeout():
    import subprocess
    return subprocess.TimeoutExpired("systemctl", 10)


class RequestFileFirstTests(Base):
    def test_request_file_removed_even_when_not_configured(self):
        self.cfg.nextcloud_app_password = ""
        req = self.cfg.path("lab.request")
        req.write_text("x")
        self.assertEqual(self.lab.run(self.cfg), 0)
        self.assertFalse(req.exists())

    def test_request_file_removed_even_when_disabled(self):
        self.cfg.raw["lab"]["enabled"] = False
        req = self.cfg.path("lab.request")
        req.write_text("x")
        self.lab.run(self.cfg)
        self.assertFalse(req.exists())


class ScrubNextcloudTests(Base):
    def test_user_and_url_are_not_scrubbed_but_the_password_is(self):
        from cybershorts import alerts
        self.cfg.nextcloud_user = "cybershorts-bot"
        text = ("cybershorts-bot.service failed: https://cloud.home.lan/x user cybershorts-bot "
                "password pw-secret-123")
        out = alerts.scrub(self.cfg, text)
        self.assertIn("cybershorts-bot.service", out)
        self.assertIn("https://cloud.home.lan/x", out)
        self.assertNotIn("pw-secret-123", out)
        short = self.pipeline._short_error(self.cfg, RuntimeError(text))
        self.assertIn("cybershorts-bot.service", short)
        self.assertIn("https://cloud.home.lan", short)
        self.assertNotIn("pw-secret-123", short)



if __name__ == "__main__":
    unittest.main()
