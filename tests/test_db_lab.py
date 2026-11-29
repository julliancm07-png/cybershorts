"""Lab DB helpers: idempotent migrate, lab_files CRUD with allowlist, and lab kinds excluded from news queries."""
import os
import sqlite3
import tempfile
import unittest


class DbLabTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_app_dir = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, db

        self.db = db
        self.cfg = config.load()
        self.conn = db.connect(self.cfg)
        db.init(self.conn)
        self.conn.execute(
            "INSERT INTO stories(url,title,source,published,summary,seen_at,used) VALUES(?,?,?,?,?,?,1)",
            ("https://example.com/a", "Story A", "Test", None, "Summary A", "2026-11-01T00:00:00"),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        if self._old_app_dir is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app_dir
        self._tmp.cleanup()

    def _draft(self, *, kind=None, series=None, status="published", youtube_id="yt1",
               updated_at="2026-11-20T10:00:00", story_url="https://example.com/a"):
        cur = self.conn.execute(
            "INSERT INTO drafts(story_url,status,data_json,youtube_id,created_at,updated_at,series)"
            " VALUES(?,?,?,?,?,?,?)",
            (story_url, status, "{}", youtube_id, updated_at, updated_at, series),
        )
        if kind is not None:
            self.conn.execute("UPDATE drafts SET kind=? WHERE id=?", (kind, cur.lastrowid))
        self.conn.commit()
        return int(cur.lastrowid)

    # --- migrate ------------------------------------------------------------

    def test_migrate_twice_is_idempotent(self):
        self.db.migrate(self.conn)
        self.db.migrate(self.conn)
        self.db.init(self.conn)
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(drafts)").fetchall()]
        self.assertEqual(cols.count("yt_caption_id"), 1)
        tables = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        self.assertIn("lab_files", tables)
        indexes = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        self.assertIn("idx_lab_files_status", indexes)

    def test_migrate_adds_lab_columns_to_an_old_drafts_table(self):
        old = sqlite3.connect(":memory:")
        old.row_factory = sqlite3.Row
        old.execute("CREATE TABLE drafts(id INTEGER PRIMARY KEY, story_url TEXT, status TEXT,"
                    " data_json TEXT, youtube_id TEXT, created_at TEXT, updated_at TEXT)")
        old.execute("INSERT INTO drafts(story_url,status,data_json,created_at,updated_at)"
                    " VALUES('u','published','{}','2026-11-01','2026-11-01')")
        self.db.migrate(old)
        self.db.migrate(old)
        row = old.execute("SELECT yt_caption_id, kind FROM drafts").fetchone()
        self.assertIsNone(row[0])
        self.assertEqual(row[1], "regular")
        old.close()

    def test_migrate_adds_processed_at_to_an_old_lab_files_table(self):
        old = sqlite3.connect(":memory:")
        old.row_factory = sqlite3.Row
        old.execute("CREATE TABLE drafts(id INTEGER PRIMARY KEY, story_url TEXT, status TEXT, data_json TEXT)")
        # the table as it was before processed_at existed
        old.execute(self.db.LAB_FILES_DDL.split(";")[0].replace(", processed_at TEXT", ""))
        old.execute("INSERT INTO lab_files(path,status) VALUES('a.mp4','done')")
        self.db.migrate(old)
        self.db.migrate(old)
        cols = [r[1] for r in old.execute("PRAGMA table_info(lab_files)").fetchall()]
        self.assertEqual(cols.count("processed_at"), 1)
        old.close()

    def test_processed_at_set_when_a_file_reaches_a_final_state(self):
        fid = self.db.lab_file_insert(self.conn, path="a.mp4", status="processing")
        self.assertIsNone(self.db.lab_file_get(self.conn, fid)["processed_at"])
        self.db.lab_file_update(self.conn, fid, last_seen="x")
        self.assertIsNone(self.db.lab_file_get(self.conn, fid)["processed_at"])
        for st in ("done", "rejected", "failed"):
            self.conn.execute("UPDATE lab_files SET processed_at=NULL WHERE id=?", (fid,))
            self.db.lab_file_update(self.conn, fid, status=st)
            self.assertTrue(self.db.lab_file_get(self.conn, fid)["processed_at"], st)

    # --- lab_files CRUD ------------------------------------------------------

    def test_lab_file_insert_get_update_roundtrip(self):
        fid = self.db.lab_file_insert(self.conn, path="Lab/a.mp4", etag="e1", size=10, status="seen",
                                      first_seen="2026-11-29T10:00:00")
        row = self.db.lab_file_get(self.conn, fid)
        self.assertEqual(row["path"], "Lab/a.mp4")
        self.assertEqual(row["stable_polls"], 0)
        self.assertEqual(row["attempts"], 0)
        self.assertIsNotNone(row["updated_at"])
        self.assertEqual(self.db.lab_file_by_path(self.conn, "Lab/a.mp4")["id"], fid)
        self.assertIsNone(self.db.lab_file_by_path(self.conn, "Lab/missing.mp4"))

        self.db.lab_file_update(self.conn, fid, status="ready", stable_polls=2, etag="e2")
        row = self.db.lab_file_get(self.conn, fid)
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["stable_polls"], 2)
        self.assertEqual(row["etag"], "e2")

    def test_lab_file_path_is_unique(self):
        self.db.lab_file_insert(self.conn, path="Lab/a.mp4")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.lab_file_insert(self.conn, path="Lab/a.mp4")

    def test_lab_file_insert_requires_path(self):
        with self.assertRaises(ValueError):
            self.db.lab_file_insert(self.conn, etag="e1")

    def test_lab_file_insert_rejects_unknown_fields(self):
        with self.assertRaises(ValueError):
            self.db.lab_file_insert(self.conn, path="Lab/a.mp4", id=99)
        with self.assertRaises(ValueError):
            self.db.lab_file_insert(self.conn, path="Lab/a.mp4", updated_at="x")
        with self.assertRaises(ValueError):
            self.db.lab_file_insert(self.conn, path="Lab/a.mp4", bogus=1)
        self.assertEqual(self.db.lab_files(self.conn), [])

    def test_lab_file_update_rejects_unknown_and_immutable_fields(self):
        fid = self.db.lab_file_insert(self.conn, path="Lab/a.mp4", status="seen")
        for field in ("bogus", "id", "path", "updated_at"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.db.lab_file_update(self.conn, fid, **{field: "x"})
        row = self.db.lab_file_get(self.conn, fid)
        self.assertEqual(row["path"], "Lab/a.mp4")
        self.assertEqual(row["status"], "seen")

    def test_lab_file_update_sets_updated_at(self):
        fid = self.db.lab_file_insert(self.conn, path="Lab/a.mp4")
        self.conn.execute("UPDATE lab_files SET updated_at='2000-01-01T00:00:00' WHERE id=?", (fid,))
        self.conn.commit()
        self.db.lab_file_update(self.conn, fid, status="done")
        self.assertNotEqual(self.db.lab_file_get(self.conn, fid)["updated_at"], "2000-01-01T00:00:00")

    def test_lab_files_filters_by_status(self):
        self.db.lab_file_insert(self.conn, path="Lab/a.mp4", status="seen", first_seen="2026-11-02")
        self.db.lab_file_insert(self.conn, path="Lab/b.mp4", status="ready", first_seen="2026-11-01")
        self.db.lab_file_insert(self.conn, path="Lab/c.mp4", status="done", first_seen="2026-11-03")
        self.assertEqual([r["path"] for r in self.db.lab_files(self.conn)],
                         ["Lab/b.mp4", "Lab/a.mp4", "Lab/c.mp4"])
        self.assertEqual([r["path"] for r in self.db.lab_files(self.conn, ["ready", "seen"])],
                         ["Lab/b.mp4", "Lab/a.mp4"])
        self.assertEqual(self.db.lab_files(self.conn, []), [])

    # --- kind exclusion ------------------------------------------------------

    def test_news_kind_sql_lists_non_news_kinds(self):
        self.assertEqual(self.db.NON_NEWS_KINDS, ("recap", "lab", "lab_short"))
        self.assertEqual(self.db.news_kind_sql(),
                         "COALESCE(kind,'regular') NOT IN ('recap','lab','lab_short')")
        self.assertEqual(self.db.news_kind_sql("d"),
                         "COALESCE(d.kind,'regular') NOT IN ('recap','lab','lab_short')")

    def test_recap_candidates_exclude_lab_and_lab_short(self):
        regular = self._draft(youtube_id="yt-reg")
        self._draft(kind="recap", youtube_id="yt-recap")
        self._draft(kind="lab", youtube_id="yt-lab")
        self._draft(kind="lab_short", youtube_id="yt-short")
        ids = [r["id"] for r in self.db.recap_candidates(self.conn, "2026-11-13T00:00:00")]
        self.assertEqual(ids, [regular])

    def test_regular_and_null_kind_still_candidates(self):
        a = self._draft(youtube_id="yt-null")
        b = self._draft(kind="regular", youtube_id="yt-regular")
        ids = {r["id"] for r in self.db.recap_candidates(self.conn, "2026-11-13T00:00:00")}
        self.assertEqual(ids, {a, b})

    def test_lab_rows_do_not_count_toward_episode_numbers(self):
        self._draft(kind="lab", series="S", status="rendered", youtube_id=None)
        self._draft(kind="lab_short", series="S", status="rendered", youtube_id=None)
        self._draft(kind="lab", series=None, status="rendered", youtube_id=None)
        news = self._draft(series="S", status="rendered", youtube_id=None)
        self.assertEqual(self.db.next_episode(self.conn, news, "S"), 1)
        self.assertEqual(self.db.assign_episode(self.conn, news, "S"), 1)

    def test_lab_rows_skipped_when_numbering_a_later_news_draft(self):
        self._draft(kind="lab", series="S", status="rendered", youtube_id=None)
        first = self._draft(series="S", status="rendered", youtube_id=None)
        second = self._draft(series="S", status="rendered", youtube_id=None)
        self.assertEqual(self.db.assign_episode(self.conn, first, "S"), 1)
        self.assertEqual(self.db.assign_episode(self.conn, second, "S"), 2)


if __name__ == "__main__":
    unittest.main()
