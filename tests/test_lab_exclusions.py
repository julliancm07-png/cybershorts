import json
import os
import tempfile
import time
import unittest
from unittest import mock


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db

        self.db = db
        self.cfg = config.load()
        self.conn = db.connect(self.cfg)
        db.init(self.conn)
        self.ids = {}
        for kind in ("regular", "recap", "lab", "lab_short"):
            i = db.create_draft(self.conn, f"u:{kind}", "published", json.dumps({"title": kind}), kind=kind)
            db.update_draft(self.conn, i, youtube_id=f"yt_{kind}")
            self.ids[kind] = i

    def tearDown(self):
        self.conn.close()
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()


class ExclusionTests(Base):
    def test_recap_candidates_only_regular(self):
        rows = self.db.recap_candidates(self.conn, "2000-01-01T00:00:00")
        self.assertEqual([r["kind"] for r in rows], ["regular"])

    def test_account_week_ignores_non_news(self):
        from cybershorts import recap

        old = "2026-01-05T10:00:00"
        for kind in ("recap", "lab", "lab_short"):
            self.conn.execute("UPDATE drafts SET created_at=? WHERE id=?", (old, self.ids[kind]))
        self.conn.commit()
        # regular Short was created just now: week 1 even though lab rows are months older
        self.assertEqual(recap.account_week(self.cfg, self.conn), 1)
        self.conn.execute("UPDATE drafts SET created_at='2026-03-02T10:00:00' WHERE id=?", (self.ids["regular"],))
        self.conn.commit()
        with_regular = recap.account_week(self.cfg, self.conn, now=recap._parse_ts("2026-03-30T12:00:00"))
        self.conn.execute("UPDATE drafts SET created_at=? WHERE id=?", ("2026-03-30T10:00:00", self.ids["regular"]))
        self.conn.commit()
        self.assertEqual(recap.account_week(self.cfg, self.conn, now=recap._parse_ts("2026-03-30T12:00:00")), 1)
        self.assertGreater(with_regular, 1)

    def test_next_episode_ignores_non_news(self):
        for kind in ("recap", "lab", "lab_short"):
            self.conn.execute("UPDATE drafts SET series=NULL, episode=7 WHERE id=?", (self.ids[kind],))
        self.conn.execute("UPDATE drafts SET series=NULL, episode=2 WHERE id=?", (self.ids["regular"],))
        self.conn.commit()
        where, args = self.db._live_where(None, False, None)
        rows = self.conn.execute(f"SELECT kind FROM drafts WHERE {where}", args).fetchall()
        self.assertEqual([r[0] for r in rows], ["regular"])

    def test_news_kind_sql_alias(self):
        self.assertIn("d.kind", self.db.news_kind_sql("d"))
        self.assertEqual(set(self.db.NON_NEWS_KINDS), {"recap", "lab", "lab_short"})


class AnalyticsTests(Base):
    def test_learnings_ignore_lab_kinds_report_keeps_them(self):
        from cybershorts import analytics

        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 10 * 86400))
        for i in self.ids.values():
            self.conn.execute("UPDATE drafts SET updated_at=?, created_at=? WHERE id=?", (old, old, i))
        self.conn.commit()
        stats = {f"yt_{k}": {"views": 100 + n, "likes": 1, "comments": 0}
                 for n, k in enumerate(self.ids)}
        captured = {}

        def fake_chat(cfg, prompt, **kw):
            captured["prompt"] = json.dumps(prompt)
            return "- keep hooks short"

        def fake_report(cfg, vids, learnings):
            captured["report_ids"] = sorted(v["id"] for v in vids)
            return "r"

        self.cfg.raw["analytics"]["min_videos"] = 1
        with mock.patch.object(analytics.youtube, "video_stats", return_value=stats), \
                mock.patch.object(analytics.youtube, "analytics_stats", return_value={}), \
                mock.patch.object(analytics.youtube, "has_scope", return_value=True), \
                mock.patch.object(analytics, "build_report", side_effect=fake_report), \
                mock.patch.object(analytics, "_send"), \
                mock.patch.object(analytics, "write_learnings"), \
                mock.patch.object(analytics.writer, "chat", side_effect=fake_chat):
            res = analytics.run(self.cfg)
        self.assertEqual(res["videos"], 4)
        self.assertEqual(captured["report_ids"], sorted(f"yt_{k}" for k in self.ids))
        prompt = captured["prompt"]
        self.assertIn("kind: regular", prompt)
        for k in ("recap", "lab", "lab_short"):
            self.assertNotIn(f"kind: {k} ", prompt)

    def test_recap_flag_covers_lab_kinds(self):
        import inspect
        from cybershorts import analytics

        src = inspect.getsource(analytics)
        self.assertIn("in db.NON_NEWS_KINDS", src)


if __name__ == "__main__":
    unittest.main()
