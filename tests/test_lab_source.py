"""lab_source: PROPFIND parsing, https/verify gates, HTTP error mapping, download checks, state machine."""
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import requests

FIX = Path(__file__).parent / "fixtures" / "lab_propfind"
FOLDER = "/remote.php/dav/files/jules/cybershorts-lab/"
PW = "s3cr3t-App-Pw/9"


class FakeResp:
    def __init__(self, status=207, body=b"", headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i:i + n]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if self.exc:
            raise self.exc
        return self.resp

    def get(self, url, **kw):
        return self.request("GET", url, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db, lab_source

        self.db, self.ls = db, lab_source
        self.cfg = config.load()
        self.cfg.nextcloud_url = "https://cloud.home.lan/"
        self.cfg.nextcloud_user = "jules"
        self.cfg.nextcloud_app_password = PW
        self.conn = db.connect(self.cfg)
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def xml(self, name):
        return (FIX / name).read_bytes()


class ParseTests(Base):
    def test_basic(self):
        files = self.ls.parse_propfind(self.xml("basic.xml"), FOLDER)
        self.assertEqual([f.name for f in files], ["proxmox-setup.mp4", "kali-nmap-scan.mkv"])
        f = files[0]
        self.assertEqual((f.size, f.etag, f.fileid, f.content_type),
                         (1288490188, "a1b2c3d4e5f6", "4201", "video/mp4"))
        self.assertIn("2026", f.mtime)

    def test_encoded_names_and_absolute_href(self):
        files = self.ls.parse_propfind(self.xml("encoded_names.xml"), FOLDER)
        self.assertEqual([f.name for f in files], [
            "Homelab VLAN setup part 1.mp4", "café DNS – AdGuard.mp4", "Wireshark #1 (final).mov"])

    def test_collections_and_temp_skipped(self):
        files = self.ls.parse_propfind(self.xml("collections_and_temp.xml"), FOLDER)
        self.assertEqual([f.name for f in files],
                         ["good-take.mp4", "notes.txt", "UPPER.MKV"])  # no extension filter here

    def test_extension_filter(self):
        files = self.ls.parse_propfind(self.xml("collections_and_temp.xml"), FOLDER,
                                       [".mp4", ".mkv", ".mov"])
        self.assertEqual([f.name for f in files], ["good-take.mp4", "UPPER.MKV"])

    def test_non_200_propstats(self):
        files = self.ls.parse_propfind(self.xml("non200.xml"), FOLDER)
        self.assertEqual([f.name for f in files], ["ok.mp4"])  # broken.mp4 has only a 404 propstat
        self.assertEqual(files[0].fileid, "")  # fileid was in the 404 propstat
        self.assertEqual(files[0].etag, "abc123")

    def test_traversal_names_rejected(self):
        body = ('<d:multistatus xmlns:d="DAV:">'
                + "".join(f'<d:response><d:href>{FOLDER}{n}</d:href><d:propstat><d:prop>'
                          '<d:getetag>"x"</d:getetag><d:getcontentlength>1</d:getcontentlength>'
                          '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
                          for n in ("..%2Fevil.mp4", "a%2Fb.mp4", "sub/dir.mp4", "..mp4"))
                + "</d:multistatus>")
        self.assertEqual(self.ls.parse_propfind(body, FOLDER), [])

    def test_outside_folder_ignored(self):
        body = ('<d:multistatus xmlns:d="DAV:"><d:response><d:href>/remote.php/dav/files/jules/other/x.mp4'
                '</d:href><d:propstat><d:prop><d:getetag>"x"</d:getetag></d:prop>'
                '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>')
        self.assertEqual(self.ls.parse_propfind(body, FOLDER), [])

    def test_bad_xml_and_dtd(self):
        with self.assertRaises(self.ls.NextcloudError):
            self.ls.parse_propfind("<not xml", FOLDER)
        with self.assertRaises(self.ls.NextcloudError):
            self.ls.parse_propfind('<!DOCTYPE x [<!ENTITY a "b">]><d:multistatus xmlns:d="DAV:"/>', FOLDER)


class UrlAndVerifyTests(Base):
    def test_https_enforced(self):
        for bad in ("http://cloud.home.lan", "ftp://x", "cloud.home.lan", ""):
            self.cfg.nextcloud_url = bad
            with self.assertRaises(self.ls.NextcloudError) as cm:
                self.ls.base_url(self.cfg)
            self.assertNotIn(PW, str(cm.exception))
        self.cfg.nextcloud_url = "https://cloud.home.lan///"
        self.assertEqual(self.ls.base_url(self.cfg), "https://cloud.home.lan")

    def test_folder_url_quoting(self):
        self.cfg.nextcloud_user = "ju les@x"
        self.cfg.raw["lab"]["folder"] = "my lab/ü"
        self.assertEqual(self.ls.folder_url(self.cfg),
                         "https://cloud.home.lan/remote.php/dav/files/ju%20les%40x/my%20lab/%C3%BC/")
        self.assertNotIn(PW, self.ls.folder_url(self.cfg))

    def test_verify_gate(self):
        ev = self.ls.effective_verify
        cases = [("https://10.0.0.5", False), ("https://192.168.1.9:8443", False),
                 ("https://127.0.0.1", False), ("https://169.254.1.1", False),
                 ("https://cloud.lan", False), ("https://nc.home.lan", False),
                 ("https://nc.local", False), ("https://[::1]", False)]
        self.cfg.raw["lab"]["verify_tls"] = False
        for url, want in cases:
            self.cfg.nextcloud_url = url
            self.assertIs(ev(self.cfg), want, url)
        self.cfg.raw["lab"]["verify_tls"] = True
        self.cfg.nextcloud_url = "https://10.0.0.5"
        self.assertIs(ev(self.cfg), True)

    def test_public_host_verifies_and_warns(self):
        self.cfg.nextcloud_url = "https://cloud.example.com"
        self.cfg.raw["lab"]["verify_tls"] = False
        with self.assertLogs("cybershorts", "WARNING") as cm:
            self.assertIs(self.ls.effective_verify(self.cfg), True)
        self.assertIn("ignored", cm.output[0])
        self.cfg.nextcloud_url = "https://8.8.8.8"
        with self.assertLogs("cybershorts", "WARNING"):
            self.assertIs(self.ls.effective_verify(self.cfg), True)

    def test_ca_bundle_wins(self):
        self.cfg.raw["lab"]["ca_bundle"] = "/etc/ssl/my-ca.pem"
        self.assertEqual(self.ls.effective_verify(self.cfg), "/etc/ssl/my-ca.pem")
        self.cfg.nextcloud_url = "https://cloud.example.com"
        self.assertEqual(self.ls.effective_verify(self.cfg), "/etc/ssl/my-ca.pem")

    def test_session(self):
        s = self.ls._session(self.cfg)
        self.assertEqual(s.auth, ("jules", PW))
        self.assertFalse(s.trust_env)
        self.assertEqual(s.headers["User-Agent"], "cybershorts")

    def test_configured(self):
        self.assertTrue(self.ls.configured(self.cfg))
        self.cfg.nextcloud_app_password = ""
        self.assertFalse(self.ls.configured(self.cfg))
        self.cfg.nextcloud_app_password = PW
        self.cfg.raw["lab"]["enabled"] = False
        self.assertFalse(self.ls.configured(self.cfg))


class PropfindTests(Base):
    def run_pf(self, resp=None, exc=None):
        sess = FakeSession(resp, exc)
        with self.assertLogs("cybershorts", "DEBUG") as logs:
            logging.getLogger("cybershorts").debug("marker")
            try:
                out = self.ls.propfind(self.cfg, session=sess)
                err = None
            except self.ls.NextcloudError as e:
                out, err = None, e
        for line in logs.output:
            self.assertNotIn(PW, line)
        return out, err, sess

    def test_ok_request_shape(self):
        out, err, sess = self.run_pf(FakeResp(207, self.xml("basic.xml")))
        self.assertIsNone(err)
        self.assertEqual(len(out), 2)
        method, url, kw = sess.calls[0]
        self.assertEqual(method, "PROPFIND")
        self.assertEqual(url, "https://cloud.home.lan" + FOLDER)
        self.assertIs(kw["allow_redirects"], False)
        self.assertEqual(kw["headers"]["Depth"], "1")
        self.assertEqual(kw["timeout"], (10, 60))
        self.assertIs(kw["verify"], False)
        self.assertNotIn(PW, url)
        self.assertIn("getetag", kw["data"])

    def test_subpath_install_lists_files(self):
        """NEXTCLOUD_URL=https://host/nextcloud: hrefs carry /nextcloud/remote.php/..."""
        self.cfg.nextcloud_url = "https://cloud.home.lan/nextcloud/"
        xml = (b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
               b'<d:response><d:href>/nextcloud/remote.php/dav/files/jules/cybershorts-lab/</d:href><d:propstat>'
               b'<d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>'
               b'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
               b'<d:response><d:href>/nextcloud/remote.php/dav/files/jules/cybershorts-lab/my%20walk.mkv</d:href>'
               b'<d:propstat><d:prop><d:getetag>"x1"</d:getetag><d:getcontentlength>10</d:getcontentlength>'
               b'<d:resourcetype/></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
               b'</d:multistatus>')
        out, err, sess = self.run_pf(FakeResp(207, xml))
        self.assertIsNone(err)
        self.assertEqual([f.name for f in out], ["my walk.mkv"])
        self.assertEqual(sess.calls[0][1], "https://cloud.home.lan/nextcloud" + FOLDER)

    def test_status_mapping(self):
        cases = [(401, "auth", "login rejected"), (404, "notfound", "not found"),
                 (400, "untrusted", "trusted_domains"), (301, "redirect", "https://"),
                 (302, "redirect", "https://"), (307, "redirect", "https://"),
                 (500, "http", "HTTP 500"), (403, "http", "HTTP 403")]
        for status, kind, text in cases:
            body = b"Access through untrusted domain" if status == 400 else b"x"
            _, err, _ = self.run_pf(FakeResp(status, body))
            self.assertEqual(err.kind, kind, status)
            self.assertIn(text, str(err), status)
            self.assertNotIn(PW, str(err))
            self.assertEqual(err.status, status)

    def test_transport_errors(self):
        _, err, _ = self.run_pf(exc=requests.exceptions.SSLError(f"bad cert for {PW}"))
        self.assertEqual(err.kind, "tls")
        self.assertIn("ca_bundle", str(err))
        self.assertNotIn(PW, str(err))
        _, err, _ = self.run_pf(exc=requests.exceptions.ConnectionError("refused"))
        self.assertEqual(err.kind, "unreachable")
        _, err, _ = self.run_pf(exc=requests.exceptions.ReadTimeout("slow"))
        self.assertEqual(err.kind, "unreachable")
        _, err, _ = self.run_pf(exc=requests.exceptions.InvalidURL(f"oops {PW} {requests.utils.quote(PW)}"))
        self.assertNotIn(PW, str(err))
        self.assertNotIn(requests.utils.quote(PW), str(err))

    def test_http_url_never_requested(self):
        self.cfg.nextcloud_url = "http://cloud.home.lan"
        sess = FakeSession(FakeResp(207, b""))
        with self.assertRaises(self.ls.NextcloudError):
            self.ls.propfind(self.cfg, session=sess)
        self.assertEqual(sess.calls, [])

    def test_oversize_response(self):
        big = FakeResp(207, b"x" * (5 * 1024 * 1024 + 10))
        _, err, _ = self.run_pf(big)
        self.assertEqual(err.kind, "data")
        self.assertTrue(big.closed)

    def test_200_is_not_webdav(self):
        _, err, _ = self.run_pf(FakeResp(200, b"<html>"))
        self.assertIsNotNone(err)


class DownloadTests(Base):
    def rf(self, **kw):
        d = dict(name="vid one.mp4", size=10, etag="abc", mtime="", fileid="1", content_type="video/mp4")
        d.update(kw)
        return self.ls.RemoteFile(**d)

    def dl(self, resp, rf=None, max_bytes=100):
        dest = Path(self._tmp.name) / "work" / "lab_1_src.mp4"
        sess = FakeSession(resp)
        try:
            return self.ls.download(self.cfg, rf or self.rf(), dest, max_bytes=max_bytes,
                                    session=sess), dest, sess, None
        except self.ls.NextcloudError as e:
            return None, dest, sess, e

    def test_ok(self):
        out, dest, sess, err = self.dl(FakeResp(200, b"0123456789", {"ETag": '"abc"', "Content-Length": "10"}))
        self.assertIsNone(err)
        self.assertEqual(out.read_bytes(), b"0123456789")
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        url = sess.calls[0][1]
        self.assertTrue(url.endswith("/vid%20one.mp4"))
        self.assertNotIn(PW, url)
        self.assertIs(sess.calls[0][2]["allow_redirects"], False)
        self.assertEqual(sess.calls[0][2]["timeout"], (10, 120))

    def assert_rejected(self, resp, **kw):
        out, dest, _, err = self.dl(resp, **kw)
        self.assertIsNone(out)
        self.assertIsNotNone(err)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        self.assertNotIn(PW, str(err))
        return err

    def test_oversize_by_header(self):
        self.assert_rejected(FakeResp(200, b"x" * 10, {"Content-Length": "500"}), max_bytes=100)

    def test_oversize_streaming(self):
        self.assert_rejected(FakeResp(200, b"x" * 300), rf=self.rf(size=300), max_bytes=100)

    def test_short(self):
        err = self.assert_rejected(FakeResp(200, b"12345"))
        self.assertIn("5 of 10", str(err))

    def test_etag_changed(self):
        err = self.assert_rejected(FakeResp(200, b"0123456789", {"ETag": '"zzz"'}))
        self.assertIn("etag", str(err))

    def test_weak_etag_ok(self):
        out, *_ = self.dl(FakeResp(200, b"0123456789", {"ETag": 'W/"abc"'}))
        self.assertIsNotNone(out)

    def test_http_errors(self):
        for st in (401, 404, 302, 500):
            self.assert_rejected(FakeResp(st, b""))

    def test_connection_error_cleans_part(self):
        dest = Path(self._tmp.name) / "work" / "x.mp4"
        sess = FakeSession(exc=requests.exceptions.ConnectionError("nope"))
        with self.assertRaises(self.ls.NextcloudError):
            self.ls.download(self.cfg, self.rf(), dest, max_bytes=100, session=sess)


class StateMachineTests(Base):
    def setUp(self):
        super().setUp()
        self.t = datetime(2026, 11, 29, 12, 0, 0)
        self.sent = []

    def rf(self, name="a.mp4", size=100, etag="e1"):
        return self.ls.RemoteFile(name, size, etag, "Sat", "9", "video/mp4")

    def poll(self, files, advance=0):
        self.t += timedelta(seconds=advance)
        return self.ls.poll(self.cfg, self.conn, files, self.t, notify=self.sent.append)

    def row(self, name):
        return self.db.lab_file_by_path(self.conn, name)

    def test_new_seen_ready(self):
        r = self.poll([self.rf()])
        self.assertEqual(len(r.new), 1)
        self.assertEqual(self.row("a.mp4")["status"], "seen")
        self.assertEqual(self.row("a.mp4")["stable_polls"], 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("a.mp4", self.sent[0])
        self.assertIn("100 B", self.sent[0])
        # second poll, stable but settle (300 s) not passed
        r = self.poll([self.rf()], 60)
        self.assertEqual((r.ready, self.row("a.mp4")["status"], self.row("a.mp4")["stable_polls"]),
                         ([], "seen", 1))
        # third poll after settle -> ready
        r = self.poll([self.rf()], 300)
        self.assertEqual(r.ready, [self.row("a.mp4")["id"]])
        self.assertEqual(self.row("a.mp4")["status"], "ready")
        self.assertEqual(self.ls.next_ready(self.conn)["path"], "a.mp4")
        self.assertEqual(len(self.sent), 1)  # no further notifications

    def test_not_ready_after_single_poll_even_if_old(self):
        self.poll([self.rf()])
        self.t += timedelta(hours=2)  # settle satisfied but only one poll seen so far
        self.assertEqual(self.row("a.mp4")["status"], "seen")
        r = self.poll([self.rf()])
        self.assertEqual(len(r.ready), 1)

    def test_size_or_etag_change_resets(self):
        self.poll([self.rf()])
        self.poll([self.rf()], 400)
        self.assertEqual(self.row("a.mp4")["status"], "ready")
        r = self.poll([self.rf(size=200)], 10)
        self.assertEqual(len(r.changed), 1)
        row = self.row("a.mp4")
        self.assertEqual((row["status"], row["stable_polls"], row["size"]), ("seen", 0, 200))
        self.poll([self.rf(size=200)], 400)
        self.assertEqual(self.row("a.mp4")["status"], "ready")
        r = self.poll([self.rf(size=200, etag="e2")], 10)
        self.assertEqual(len(r.changed), 1)
        self.assertEqual(self.row("a.mp4")["status"], "seen")
        self.assertEqual(self.row("a.mp4")["etag"], "e2")

    def test_settle_measured_from_last_change(self):
        self.poll([self.rf()])
        self.poll([self.rf()], 200)       # stable 1, settle not reached
        r = self.poll([self.rf()], 150)   # 350 s since first seen
        self.assertEqual(len(r.ready), 1)
        self.poll([self.rf(size=5)], 1)   # change resets the clock
        r = self.poll([self.rf(size=5)], 299)
        self.assertEqual(r.ready, [])
        r = self.poll([self.rf(size=5)], 2)
        self.assertEqual(len(r.ready), 1)

    def test_mkv_mp4_duplicates_prefer_mp4(self):
        r = self.poll([self.rf("take.mkv", etag="m"), self.rf("take.mp4", etag="p")])
        self.assertEqual(self.row("take.mp4")["status"], "seen")
        self.assertEqual(self.row("take.mkv")["status"], "duplicate")
        self.assertEqual(len(r.new), 1)
        self.assertEqual(len(r.duplicates), 1)
        self.assertEqual(len(self.sent), 1)
        self.poll([self.rf("take.mkv", etag="m"), self.rf("take.mp4", etag="p")], 400)
        self.assertEqual(self.row("take.mkv")["status"], "duplicate")
        self.assertEqual(self.row("take.mp4")["status"], "ready")

    def test_mkv_seen_first_then_mp4_arrives(self):
        self.poll([self.rf("take.mkv", etag="m")])
        self.assertEqual(self.row("take.mkv")["status"], "seen")
        self.poll([self.rf("take.mkv", etag="m"), self.rf("take.mp4", etag="p")], 30)
        self.assertEqual(self.row("take.mkv")["status"], "duplicate")
        self.assertEqual(self.row("take.mp4")["status"], "seen")

    def test_mp4_new_when_mkv_already_done(self):
        self.poll([self.rf("take.mkv", etag="m")])
        self.db.lab_file_update(self.conn, self.row("take.mkv")["id"], status="done", processed_etag="m")
        r = self.poll([self.rf("take.mkv", etag="m"), self.rf("take.mp4", etag="p")], 30)
        self.assertEqual(self.row("take.mp4")["status"], "duplicate")
        self.assertEqual(r.new, [])
        self.assertEqual(self.row("take.mkv")["status"], "done")

    def test_done_changed_notified_once(self):
        self.poll([self.rf()])
        fid = self.row("a.mp4")["id"]
        self.db.lab_file_update(self.conn, fid, status="done", processed_etag="e1")
        self.sent.clear()
        self.poll([self.rf()], 30)
        self.assertEqual(self.sent, [])
        r = self.poll([self.rf(etag="e2")], 30)
        self.assertEqual(r.changed, [fid])
        self.assertEqual(len(self.sent), 1)
        self.assertIn(f"/lab redo {fid}", self.sent[0])
        self.assertEqual(self.row("a.mp4")["status"], "done")  # never auto-reprocessed
        self.poll([self.rf(etag="e2")], 30)
        self.poll([self.rf(etag="e3")], 30)
        self.assertEqual(len(self.sent), 1)

    def test_failed_and_rejected_changed_too(self):
        for st in ("failed", "rejected"):
            name = f"{st}.mp4"
            self.poll([self.rf(name)])
            self.db.lab_file_update(self.conn, self.row(name)["id"], status=st, processed_etag="e1")
            self.sent.clear()
            self.poll([self.rf(name, etag="new")], 5)
            self.assertEqual(len(self.sent), 1)

    def test_vanished_is_gone_and_returns(self):
        self.poll([self.rf("a.mp4"), self.rf("b.mp4")])
        self.poll([self.rf("a.mp4"), self.rf("b.mp4")], 400)
        r = self.poll([self.rf("a.mp4")], 10)
        self.assertEqual(r.gone, [self.row("b.mp4")["id"]])
        self.assertEqual(self.row("b.mp4")["status"], "gone")
        self.assertEqual(self.row("a.mp4")["status"], "ready")
        r = self.poll([self.rf("a.mp4"), self.rf("b.mp4")], 10)
        self.assertEqual(self.row("b.mp4")["status"], "seen")
        self.assertEqual(len(r.new), 1)

    def test_done_not_marked_gone(self):
        self.poll([self.rf()])
        self.db.lab_file_update(self.conn, self.row("a.mp4")["id"], status="done", processed_etag="e1")
        self.poll([], 10)
        self.assertEqual(self.row("a.mp4")["status"], "done")

    def test_processing_untouched(self):
        self.poll([self.rf()])
        fid = self.row("a.mp4")["id"]
        self.ls.start_processing(self.conn, fid)
        self.assertEqual(self.row("a.mp4")["attempts"], 1)
        self.poll([self.rf(etag="zz")], 10)
        self.poll([], 10)
        self.assertEqual(self.row("a.mp4")["status"], "processing")

    def test_aware_clock_ok(self):
        from datetime import timezone
        t = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        self.ls.poll(self.cfg, self.conn, [self.rf()], t, notify=self.sent.append)
        self.ls.poll(self.cfg, self.conn, [self.rf()], t + timedelta(seconds=301), notify=self.sent.append)
        self.assertEqual(self.row("a.mp4")["status"], "ready")

    def test_notify_failure_does_not_break(self):
        def boom(text):
            raise RuntimeError(f"tg down {PW}")
        with self.assertLogs("cybershorts", "WARNING") as cm:
            self.ls.poll(self.cfg, self.conn, [self.rf()], self.t, notify=boom)
        self.assertEqual(self.row("a.mp4")["status"], "seen")
        self.assertNotIn(PW, "\n".join(cm.output))

    def test_default_notifier_uses_pipeline_notify(self):
        with mock.patch("cybershorts.pipeline._notify") as n:
            self.ls.poll(self.cfg, self.conn, [self.rf()], self.t)
        n.assert_called_once()
        self.assertIn("a.mp4", n.call_args[0][1])
        self.assertNotIn(PW, n.call_args[0][1])

    def test_recover_stale(self):
        for name, attempts in (("a.mp4", 1), ("b.mp4", 2)):
            self.db.lab_file_insert(self.conn, path=name, status="processing", attempts=attempts,
                                          first_seen="2026-11-29T00:00:00")
        ids = self.ls.recover_stale(self.conn)
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.row("a.mp4")["status"], "ready")
        b = self.row("b.mp4")
        self.assertEqual(b["status"], "failed")
        self.assertIn("interrupted", b["error"])
        self.assertEqual(self.ls.recover_stale(self.conn), [])

    def test_next_ready_oldest(self):
        self.assertIsNone(self.ls.next_ready(self.conn))
        self.db.lab_file_insert(self.conn, path="late.mp4", status="ready", first_seen="2026-11-29T02:00:00")
        self.db.lab_file_insert(self.conn, path="early.mp4", status="ready", first_seen="2026-11-29T01:00:00")
        self.db.lab_file_insert(self.conn, path="seen.mp4", status="seen", first_seen="2026-11-29T00:00:00")
        self.assertEqual(self.ls.next_ready(self.conn)["path"], "early.mp4")

    def test_redo(self):
        fid = self.db.lab_file_insert(self.conn, path="a.mp4", status="failed", attempts=2, error="boom",
                                      changed_notified=1, first_seen="2026-11-29T00:00:00",
                                      etag="e1", size=1, changed_at="2026-11-29T00:00:00")
        row = self.ls.redo(self.conn, str(fid))
        self.assertEqual((row["status"], row["stable_polls"], row["attempts"], row["error"],
                          row["changed_notified"]), ("seen", 1, 0, None, 0))
        # next poll with same listing and old changed_at -> ready
        r = self.ls.poll(self.cfg, self.conn, [self.ls.RemoteFile("a.mp4", 1, "e1", "", "", "")],
                         datetime(2026, 11, 29, 12, 0), notify=self.sent.append)
        self.assertEqual(r.ready, [fid])
        self.assertIsNone(self.ls.redo(self.conn, "999"))
        self.assertIsNone(self.ls.redo(self.conn, "nonsense"))

    def test_redo_last_is_the_newest_processed_not_the_newest_touched(self):
        old = self.db.lab_file_insert(self.conn, path="old.mp4", status="done", first_seen="a",
                                      processed_at="2026-11-01T10:00:00")
        new = self.db.lab_file_insert(self.conn, path="new.mp4", status="failed", first_seen="b",
                                      processed_at="2026-11-02T10:00:00")
        pending = self.db.lab_file_insert(self.conn, path="p.mp4", status="seen", first_seen="c")
        self.db.lab_file_update(self.conn, old, last_seen="polled just now")   # a poll rewrites updated_at
        self.db.lab_file_update(self.conn, pending, last_seen="polled just now")
        self.assertEqual(self.ls.redo(self.conn, "last")["id"], new)

    def test_redo_last_ties_break_on_id(self):
        self.db.lab_file_insert(self.conn, path="a.mp4", status="done", first_seen="a",
                                    processed_at="2026-11-01T10:00:00")
        b = self.db.lab_file_insert(self.conn, path="b.mp4", status="rejected", first_seen="a",
                                    processed_at="2026-11-01T10:00:00")
        self.assertEqual(self.ls.redo(self.conn, "last")["id"], b)

    def test_redo_last_and_processing_refused(self):
        a = self.db.lab_file_insert(self.conn, path="a.mp4", status="done", first_seen="x")
        b = self.db.lab_file_insert(self.conn, path="b.mp4", status="done", first_seen="y")
        self.assertEqual(self.ls.redo(self.conn, "last")["id"], b)
        self.db.lab_file_update(self.conn, a, status="processing")
        self.assertIsNone(self.ls.redo(self.conn, str(a)))
        self.conn.execute("DELETE FROM lab_files")
        self.assertIsNone(self.ls.redo(self.conn, "last"))


class MiscTests(Base):
    def test_request_check_touches_file(self):
        p = self.ls.request_check(self.cfg)
        self.assertEqual(p, self.cfg.path("lab.request"))
        self.assertTrue(p.exists())

    def test_free_space(self):
        usage = mock.Mock(free=3 * 1024 ** 3)
        with mock.patch("shutil.disk_usage", return_value=usage):
            self.assertTrue(self.ls.free_space_ok(self.cfg, 900 * 1024 ** 2))   # 0.9 + 2 GB < 3 GB
            self.assertFalse(self.ls.free_space_ok(self.cfg, 1500 * 1024 ** 2))

    def test_cleanup_work(self):
        work = self.cfg.path("work")
        old, new, other = work / "lab_1_src.mp4", work / "lab_2_src.mp4", work / "draft_1.srt"
        d = work / "lab_3_tmp"
        d.mkdir()
        (d / "f").write_text("x")
        for p in (old, new, other):
            p.write_text("x")
        past = 1_000_000_000
        for p in (old, other, d):
            os.utime(p, (past, past))
        self.assertEqual(self.ls.cleanup_work(self.cfg, 7), 2)
        self.assertFalse(old.exists())
        self.assertFalse(d.exists())
        self.assertTrue(new.exists())
        self.assertTrue(other.exists())  # not a lab_ temp

    def test_human_size(self):
        self.assertEqual(self.ls.human_size(1288490188), "1.2 GB")
        self.assertEqual(self.ls.human_size(2048), "2 KB")
        self.assertEqual(self.ls.human_size(None), "unknown size")


if __name__ == "__main__":
    unittest.main()
