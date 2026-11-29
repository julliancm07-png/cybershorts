import os
import tempfile
import unittest
from unittest import mock

from googleapiclient.errors import HttpError

from cybershorts import youtube


class Cfg:
    def __init__(self, d=None, **vals):
        self.d = d or tempfile.gettempdir()
        self.vals = {"youtube.privacy": "unlisted", "youtube.contains_synthetic_media": True}
        self.vals.update(vals)

    def path(self, *parts):
        return os.path.join(self.d, *parts)

    def get(self, k, default=None):
        return self.vals.get(k, default)


def http_err(status):
    return HttpError(mock.Mock(status=status, reason="x"), b"{}")


class UploadBodyTests(unittest.TestCase):
    def setUp(self):
        fd, self.video = tempfile.mkstemp(suffix=".mp4")
        os.write(fd, b"v")
        os.close(fd)
        self.addCleanup(os.unlink, self.video)
        self.yt = mock.Mock()
        self.req = self.yt.videos.return_value.insert
        self.req.return_value.next_chunk.return_value = (None, {"id": "X"})

    def captured(self, cfg, **kw):
        with mock.patch.object(youtube, "get_service", return_value=self.yt), \
                mock.patch("googleapiclient.http.MediaFileUpload"):
            vid = youtube.upload(cfg, self.video, "T <1>", "desc", ["a", "b"], **kw)
        self.assertEqual(vid, "X")
        return self.req.call_args.kwargs["body"]

    def test_default_body_identical_to_previous_code_path(self):
        cfg = Cfg()
        body = self.captured(cfg)
        # Exactly what youtube.upload built before the optional params existed.
        expected = {
            "snippet": {
                "title": "T 1",
                "description": "desc",
                "tags": ["a", "b"],
                "categoryId": "28",
            },
            "status": {
                "privacyStatus": "unlisted",
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": True,
            },
        }
        self.assertEqual(body, expected)
        self.assertNotIn("defaultLanguage", body["snippet"])
        self.assertNotIn("defaultAudioLanguage", body["snippet"])

    def test_explicit_none_equals_omitted(self):
        cfg = Cfg()
        self.assertEqual(self.captured(cfg),
                         self.captured(cfg, privacy=None, synthetic=None, language=None))

    def test_new_params_set_fields(self):
        body = self.captured(Cfg(), privacy="private", synthetic=False, language="en")
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertIs(body["status"]["containsSyntheticMedia"], False)
        self.assertEqual(body["snippet"]["defaultLanguage"], "en")
        self.assertEqual(body["snippet"]["defaultAudioLanguage"], "en")

    def test_synthetic_coerced_to_bool(self):
        body = self.captured(Cfg(), synthetic=1)
        self.assertIs(body["status"]["containsSyntheticMedia"], True)

    def test_synthetic_false_overrides_config_true(self):
        body = self.captured(Cfg(), synthetic=False)
        self.assertIs(body["status"]["containsSyntheticMedia"], False)
        self.assertEqual(body["status"]["privacyStatus"], "unlisted")

    def test_privacy_only_leaves_language_absent(self):
        body = self.captured(Cfg(), privacy="public")
        self.assertEqual(body["status"]["privacyStatus"], "public")
        self.assertNotIn("defaultLanguage", body["snippet"])


class CaptionTests(unittest.TestCase):
    def setUp(self):
        fd, self.srt = tempfile.mkstemp(suffix=".srt")
        os.write(fd, b"1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        os.close(fd)
        self.addCleanup(os.unlink, self.srt)
        self.yt = mock.Mock()
        self.insert = self.yt.captions.return_value.insert

    def run_upload(self, side_effect, cfg=None, scopes=None):
        if scopes is None:
            scopes = [youtube.SCOPE_FORCE_SSL]
        self.insert.return_value.execute.side_effect = side_effect
        with mock.patch.object(youtube, "granted_scopes", return_value=set(scopes)), \
                mock.patch.object(youtube, "get_service", return_value=self.yt), \
                mock.patch("googleapiclient.http.MediaFileUpload") as mfu, \
                mock.patch.object(youtube.time, "sleep") as sl:
            res = youtube.upload_caption(cfg or Cfg(), "VID", self.srt)
        return res, mfu, sl

    def test_success_sends_expected_request(self):
        (cid, reason), mfu, sl = self.run_upload([{"id": "C1"}])
        self.assertEqual((cid, reason), ("C1", "ok"))
        kw = self.insert.call_args.kwargs
        self.assertEqual(kw["part"], "snippet")
        self.assertEqual(kw["body"], {"snippet": {"videoId": "VID", "language": "en",
                                                  "name": "English", "isDraft": False}})
        self.assertEqual(mfu.call_args.kwargs["mimetype"], "application/octet-stream")
        self.assertIs(mfu.call_args.kwargs["resumable"], False)
        sl.assert_not_called()

    def test_custom_language_and_name(self):
        self.insert.return_value.execute.side_effect = [{"id": "C2"}]
        with mock.patch.object(youtube, "granted_scopes", return_value={youtube.SCOPE_FORCE_SSL}), \
                mock.patch.object(youtube, "get_service", return_value=self.yt), \
                mock.patch("googleapiclient.http.MediaFileUpload"):
            youtube.upload_caption(Cfg(), "VID", self.srt, language="de", name="Deutsch")
        body = self.insert.call_args.kwargs["body"]["snippet"]
        self.assertEqual((body["language"], body["name"]), ("de", "Deutsch"))

    def test_missing_scope_skips_without_calling_api(self):
        with mock.patch.object(youtube, "granted_scopes", return_value={youtube.SCOPE_UPLOAD}), \
                mock.patch.object(youtube, "get_service") as gs:
            cid, reason = youtube.upload_caption(Cfg(), "VID", self.srt)
        self.assertIsNone(cid)
        self.assertEqual(reason, "missing YouTube permission for captions; re-run auth_youtube.py")
        gs.assert_not_called()

    def test_broad_scope_covers_force_ssl(self):
        (cid, _), _, _ = self.run_upload([{"id": "C3"}], scopes=[youtube.SCOPE_BROAD])
        self.assertEqual(cid, "C3")

    def test_5xx_then_success(self):
        (cid, reason), _, sl = self.run_upload([http_err(503), {"id": "C4"}])
        self.assertEqual((cid, reason), ("C4", "ok"))
        sl.assert_called_once_with(5)
        self.assertEqual(self.insert.call_count, 2)

    def test_5xx_after_track_was_created_returns_existing_id_without_second_insert(self):
        self.yt.captions.return_value.list.return_value.execute.return_value = {
            "items": [{"id": "CX", "snippet": {"name": "English"}}]}
        (cid, reason), _, sl = self.run_upload([http_err(503), {"id": "DUP"}])
        self.assertEqual((cid, reason), ("CX", "ok"))
        self.assertEqual(self.insert.call_count, 1)   # no duplicate track

    def test_5xx_retry_still_inserts_when_no_track_exists(self):
        self.yt.captions.return_value.list.return_value.execute.return_value = {"items": []}
        (cid, _), _, _ = self.run_upload([http_err(503), {"id": "C5"}])
        self.assertEqual(cid, "C5")
        self.assertEqual(self.insert.call_count, 2)

    def test_5xx_twice_fails_with_reason(self):
        (cid, reason), _, sl = self.run_upload([http_err(500), http_err(500)])
        self.assertIsNone(cid)
        self.assertEqual(reason, "HTTP 500")
        self.assertEqual(self.insert.call_count, 2)

    def test_4xx_fails_without_retry(self):
        (cid, reason), _, sl = self.run_upload([http_err(400)])
        self.assertIsNone(cid)
        self.assertEqual(reason, "HTTP 400")
        self.assertEqual(self.insert.call_count, 1)
        sl.assert_not_called()

    def test_never_raises(self):
        with mock.patch.object(youtube, "granted_scopes", return_value={youtube.SCOPE_FORCE_SSL}), \
                mock.patch.object(youtube, "get_service", side_effect=RuntimeError("secret-token")):
            cid, reason = youtube.upload_caption(Cfg(), "VID", self.srt)
        self.assertIsNone(cid)
        self.assertNotIn("secret-token", reason)
        self.assertEqual(reason, "RuntimeError")

    def test_unexpected_exception_during_insert_never_raises(self):
        (cid, reason), _, _ = self.run_upload([OSError("disk gone")])
        self.assertIsNone(cid)
        self.assertEqual(reason, "OSError")


class FindCaptionTests(unittest.TestCase):
    def setUp(self):
        self.yt = mock.Mock()
        self.list = self.yt.captions.return_value.list

    def find(self, resp=None, error=None, name="English"):
        if error is not None:
            self.list.return_value.execute.side_effect = error
        else:
            self.list.return_value.execute.return_value = resp
        with mock.patch.object(youtube, "get_service", return_value=self.yt):
            return youtube.find_caption(Cfg(), "VID", name)

    def test_match(self):
        resp = {"items": [
            {"id": "other", "snippet": {"name": "Deutsch"}},
            {"id": "C9", "snippet": {"name": "English"}},
        ]}
        self.assertEqual(self.find(resp), "C9")
        self.assertEqual(self.list.call_args.kwargs, {"part": "snippet", "videoId": "VID"})

    def test_no_match_returns_none(self):
        resp = {"items": [{"id": "other", "snippet": {"name": "Deutsch"}}]}
        self.assertIsNone(self.find(resp))

    def test_empty_or_missing_items(self):
        self.assertIsNone(self.find({}))
        self.assertIsNone(self.find({"items": []}))

    def test_error_returns_none(self):
        self.assertIsNone(self.find(error=http_err(403)))

    def test_service_error_returns_none(self):
        with mock.patch.object(youtube, "get_service", side_effect=RuntimeError("no token")):
            self.assertIsNone(youtube.find_caption(Cfg(), "VID", "English"))


if __name__ == "__main__":
    unittest.main()
