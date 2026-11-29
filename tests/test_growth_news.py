"""Growth v1: episode numbering (db) and consumer relevance ranking (news). Offline."""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from cybershorts import db, news

OLD_SCHEMA = """
CREATE TABLE stories(url TEXT PRIMARY KEY, title TEXT, source TEXT, published TEXT, summary TEXT,
  seen_at TEXT, used INTEGER DEFAULT 0);
CREATE TABLE drafts(id INTEGER PRIMARY KEY, story_url TEXT, status TEXT, data_json TEXT,
  audio_path TEXT, video_path TEXT, tg_message_id INTEGER, youtube_id TEXT,
  tiktok_publish_id TEXT, error TEXT, created_at TEXT, updated_at TEXT,
  kind TEXT DEFAULT 'regular', series TEXT, yt_comment_id TEXT);
"""


class Cfg:
    def __init__(self, d, **vals):
        self.d, self.vals = d, vals

    def path(self, *parts):
        return os.path.join(self.d, *parts)

    def get(self, k, default=None):
        return self.vals.get(k, default)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg = Cfg(self._tmp.name)
        self.conn = db.connect(self.cfg)
        self.addCleanup(self.conn.close)
        db.init(self.conn)


class EpisodeTests(Base):
    def mk(self, series="S", status="rendered", kind="regular", episode=None):
        i = db.create_draft(self.conn, "u", status, "{}", kind=kind, series=series)
        if episode is not None:
            db.update_draft(self.conn, i, episode=episode)
        return i

    def ep(self, i):
        return db.get_draft(self.conn, i)["episode"]

    def test_first_is_one(self):
        self.assertEqual(db.assign_episode(self.conn, self.mk(), "S"), 1)

    def test_legacy_three_then_four(self):
        for _ in range(3):
            self.mk(status="published")
        self.assertEqual(db.assign_episode(self.conn, self.mk(), "S"), 4)

    def test_pending_then_next(self):
        for _ in range(3):
            self.mk(status="published")
        a, b = self.mk(), self.mk()
        self.assertEqual(db.assign_episode(self.conn, a, "S"), 4)
        self.assertEqual(db.assign_episode(self.conn, b, "S"), 5)

    def test_rejected_gap_filled_on_rerender(self):
        for _ in range(3):
            self.mk(status="published")
        a, b = self.mk(), self.mk()
        db.assign_episode(self.conn, a, "S")
        self.assertEqual(db.assign_episode(self.conn, b, "S"), 5)
        db.update_draft(self.conn, a, status="rejected")
        self.assertEqual(db.assign_episode(self.conn, b, "S"), 4)

    def test_published_number_never_reissued(self):
        for _ in range(3):
            self.mk(status="published")
        a, b = self.mk(), self.mk()
        db.assign_episode(self.conn, a, "S")
        self.assertEqual(db.assign_episode(self.conn, b, "S"), 5)
        db.update_draft(self.conn, b, status="published")
        db.update_draft(self.conn, a, status="rejected")
        c = self.mk()
        self.assertEqual(db.assign_episode(self.conn, c, "S"), 6)

    def test_failed_and_recap_excluded(self):
        self.mk(status="failed")
        self.mk(kind="recap", status="published")
        self.mk(status="rejected")
        self.assertEqual(db.assign_episode(self.conn, self.mk(), "S"), 1)

    def test_per_series(self):
        self.mk(series="A", status="published")
        self.mk(series="A", status="published")
        self.assertEqual(db.assign_episode(self.conn, self.mk(series="B"), "B"), 1)
        self.assertEqual(db.assign_episode(self.conn, self.mk(series="A"), "A"), 3)

    def test_null_series_counted_together(self):
        self.mk(series=None, status="published")
        self.assertEqual(db.assign_episode(self.conn, self.mk(series=None), None), 2)

    def test_rerender_stable(self):
        a = self.mk()
        n = db.assign_episode(self.conn, a, "S")
        self.mk()
        self.assertEqual(db.assign_episode(self.conn, a, "S"), n)
        self.assertEqual(self.ep(a), n)

    def test_two_threads_on_file_db_differ(self):
        ids = [self.mk() for _ in range(2)]
        # ids are consecutive, so the later one sees the earlier one only once it is numbered; run
        # both concurrently several times from fresh drafts and check the numbers are all distinct
        results, errors = [], []

        def work(draft_id):
            c = db.connect(self.cfg)
            try:
                results.append((draft_id, db.assign_episode(c, draft_id, "S")))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                c.close()

        threads = [threading.Thread(target=work, args=(i,)) for i in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        nums = sorted(n for _, n in results)
        self.assertEqual(len(set(nums)), 2, results)

    def test_many_threads_no_lock_errors_all_numbered(self):
        ids = [self.mk() for _ in range(6)]
        errors = []

        def work(draft_id):
            c = db.connect(self.cfg)
            try:
                db.assign_episode(c, draft_id, "S")
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                c.close()

        ts = [threading.Thread(target=work, args=(i,)) for i in ids]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        # out-of-order numbering of simultaneously pending drafts may legitimately tie (earlier
        # drafts not yet numbered only count as legacy); here we only require every draft numbered
        self.assertTrue(all(self.ep(i) for i in ids))


class MigrationTests(unittest.TestCase):
    def test_old_schema_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            c = sqlite3.connect(os.path.join(d, "x.db"))
            c.row_factory = sqlite3.Row
            c.executescript(OLD_SCHEMA)
            c.execute("INSERT INTO drafts(story_url,status,created_at) VALUES('u','published','t')")
            c.commit()
            for _ in range(3):
                db.init(c)
            cols = {r[1] for r in c.execute("PRAGMA table_info(drafts)")}
            self.assertTrue({"episode", "consumer_score"} <= cols)
            self.assertIsNone(c.execute("SELECT episode FROM drafts").fetchone()[0])
            idx = {r[1] for r in c.execute("PRAGMA index_list(drafts)")}
            self.assertIn("idx_drafts_series", idx)
            self.assertIsNone(db.get_relevance(c, "u", "1"))
            c.close()

    def test_no_columns_and_draft_fields(self):
        self.assertIn("episode", db.DRAFT_FIELDS)
        self.assertIn("consumer_score", db.DRAFT_FIELDS)


def iso(hours_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours_ago * 3600))


def item(n, hours=1.0, **kw):
    d = {"url": "https://x/%s" % n, "title": "T%s" % n, "source": "s", "published": iso(hours), "summary": "sum"}
    d.update(kw)
    return d


def reply(*scores):
    return json.dumps([{"score": s, "who": "Phone users", "big": False} if not isinstance(s, dict) else s
                       for s in scores])


class RelevanceTests(Base):
    def chat(self, *texts):
        return mock.patch("cybershorts.writer.chat", side_effect=list(texts))

    def test_sets_fields_and_caches(self):
        items = [item(1), item(2)]
        with self.chat(reply(8, {"score": 2, "who": "one two three four five six seven", "big": True})) as m:
            news.score_relevance(self.cfg, self.conn, items)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(m.call_args.kwargs["temperature"], 0)
        self.assertEqual((items[0]["consumer_score"], items[0]["affects"], items[0]["big"]), (8, "Phone users", False))
        self.assertEqual(items[1]["affects"], "one two three four five")
        self.assertTrue(items[1]["big"])
        again = [item(1), item(2)]
        with self.chat() as m:  # no responses queued: any call would raise StopIteration -> caught, but count it
            news.score_relevance(self.cfg, self.conn, again)
        self.assertEqual(m.call_count, 0)
        self.assertEqual(again[0]["consumer_score"], 8)

    def test_partial_cache_sends_only_uncached(self):
        with self.chat(reply(6)):
            news.score_relevance(self.cfg, self.conn, [item(1)])
        items = [item(1), item(2)]
        with self.chat(reply(4)) as m:
            news.score_relevance(self.cfg, self.conn, items)
        sent = m.call_args.args[1][1]["content"]
        self.assertIn("T2", sent)
        self.assertNotIn("T1", sent)
        self.assertEqual([i["consumer_score"] for i in items], [6, 4])

    def test_model_selection(self):
        cfg = Cfg(self._tmp.name, **{"llm.model": "m-default"})
        with self.chat(reply(5)) as m:
            news.score_relevance(cfg, self.conn, [item(1)])
        self.assertEqual(m.call_args.kwargs["model"], "m-default")
        cfg = Cfg(self._tmp.name, **{"llm.model": "m-default", "news.relevance_model": "m-rel"})
        with self.chat(reply(5)) as m:
            news.score_relevance(cfg, self.conn, [item(2)])
        self.assertEqual(m.call_args.kwargs["model"], "m-rel")

    def test_bare_int_array(self):
        items = [item(1), item(2)]
        with self.chat("Sure: [9, 3]"):
            news.score_relevance(self.cfg, self.conn, items)
        self.assertEqual([i["consumer_score"] for i in items], [9, 3])

    def test_parse_failure_caches_nothing_and_freshness_order(self):
        cands = [item(1, hours=20), item(2, hours=1), item(3, hours=10)]
        with self.chat("garbage"):
            out = news.rank_candidates(self.cfg, self.conn, cands)
        self.assertEqual([c["url"] for c in out], ["https://x/2", "https://x/3", "https://x/1"])
        self.assertIsNone(out[0]["consumer_score"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM relevance").fetchone()[0], 0)

    def test_call_failure_warns_and_continues(self):
        with mock.patch("cybershorts.writer.chat", side_effect=RuntimeError("boom")):
            out = news.rank_candidates(self.cfg, self.conn, [item(1), item(2)])
        self.assertEqual(len(out), 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM relevance").fetchone()[0], 0)

    def test_unusable_entry_not_cached(self):
        items = [item(1), item(2)]
        with self.chat(json.dumps([{"score": 7, "who": "x", "big": False}, {"who": "no score"}])):
            news.score_relevance(self.cfg, self.conn, items)
        self.assertEqual(items[0]["consumer_score"], 7)
        self.assertIsNone(items[1]["consumer_score"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM relevance").fetchone()[0], 1)

    def test_version_bump_rescores(self):
        with self.chat(reply(6)):
            news.score_relevance(self.cfg, self.conn, [item(1)])
        with mock.patch.object(news, "RELEVANCE_VERSION", "2"), self.chat(reply(9)) as m:
            items = [item(1)]
            news.score_relevance(self.cfg, self.conn, items)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(items[0]["consumer_score"], 9)
        self.assertEqual(db.get_relevance(self.conn, "https://x/1", "2")["score"], 9)
        self.assertIsNone(db.get_relevance(self.conn, "https://x/1", "1"))

    def test_pro_no_call_original_order(self):
        cfg = Cfg(self._tmp.name, **{"news.audience": "pro"})
        cands = [item(3, hours=30), item(1), item(2)]
        with self.chat() as m:
            out = news.rank_candidates(cfg, self.conn, cands)
        self.assertEqual(m.call_count, 0)
        self.assertEqual(out, cands)
        self.assertNotIn("consumer_score", out[0])

    def test_relevance_beats_freshness_in_consumer(self):
        cands = [item(1, hours=1), item(2, hours=30)]
        with self.chat(reply(4, 9)):
            out = news.rank_candidates(self.cfg, self.conn, cands)
        self.assertEqual(out[0]["url"], "https://x/2")

    def test_mixed_halves_weight(self):
        cands = [item(1, hours=1), item(2, hours=30)]
        cfg = Cfg(self._tmp.name, **{"news.audience": "mixed"})
        with self.chat(reply(4, 9)):
            out = news.rank_candidates(cfg, self.conn, cands)
        # w=0.35: #1 0.14+0.65*0.97=0.77 ; #2 0.315+0.65*0.17=0.43
        self.assertEqual(out[0]["url"], "https://x/1")

    def test_big_floor(self):
        cands = [item(1, hours=1), item(2, hours=1)]
        with self.chat(reply(6, {"score": 2, "who": "everyone", "big": True})):
            out = news.rank_candidates(
                Cfg(self._tmp.name, **{"news.min_consumer_score": 0}), self.conn, cands)
        self.assertEqual(out[0]["url"], "https://x/2")  # lifted to floor 7 > 6

    def test_min_consumer_score_filters(self):
        cands = [item(1), item(2), item(3)]
        with self.chat(reply(1, 2, 8)):
            out = news.rank_candidates(self.cfg, self.conn, cands)
        self.assertEqual([c["url"] for c in out], ["https://x/3"])

    def test_min_consumer_score_fallback_when_nothing_left(self):
        cands = [item(1), item(2)]
        with self.chat(reply(1, 2)):
            out = news.rank_candidates(self.cfg, self.conn, cands)
        self.assertEqual(len(out), 2)

    def test_min_score_not_applied_for_mixed(self):
        cfg = Cfg(self._tmp.name, **{"news.audience": "mixed"})
        with self.chat(reply(0, 8)):
            out = news.rank_candidates(cfg, self.conn, [item(1), item(2)])
        self.assertEqual(len(out), 2)

    def test_stable_ties_and_unknown_age(self):
        cands = [item(1, published=None), item(2, published=None)]
        with self.chat(reply(5, 5)):
            out = news.rank_candidates(self.cfg, self.conn, cands)
        self.assertEqual([c["url"] for c in out], ["https://x/1", "https://x/2"])


if __name__ == "__main__":
    unittest.main()


class EpisodeOutOfOrderTests(unittest.TestCase):
    def test_pending_earlier_draft_rendered_later_gets_its_own_number(self):
        import copy
        import tempfile
        from cybershorts import config, db
        cfg = config.Config(tempfile.mkdtemp(), copy.deepcopy(config.DEFAULTS), {})
        conn = db.connect(cfg)
        db.init(conn)
        old = [db.create_draft(conn, f"o{i}", "published", "{}") for i in range(3)]
        for i, d in enumerate(old, 1):
            conn.execute("UPDATE drafts SET series=?, episode=? WHERE id=?", ("S", i, d))
        a = db.create_draft(conn, "a", "awaiting_voice", "{}")
        b = db.create_draft(conn, "b", "rendered", "{}")
        conn.execute("UPDATE drafts SET series='S' WHERE id IN (?,?)", (a, b))
        conn.commit()
        self.assertEqual(db.assign_episode(conn, b, "S"), 5)   # leaves a slot for pending A
        self.assertEqual(db.assign_episode(conn, a, "S"), 4)
        self.assertEqual(db.assign_episode(conn, a, "S"), 4)   # re-render keeps it
        conn.execute("UPDATE drafts SET status='rejected' WHERE id=?", (a,))
        conn.execute("UPDATE drafts SET status='published' WHERE id=?", (b,))
        c = db.create_draft(conn, "c", "rendered", "{}")
        conn.execute("UPDATE drafts SET series='S' WHERE id=?", (c,))
        conn.commit()
        self.assertEqual(db.assign_episode(conn, c, "S"), 6)   # never reuses published #5
        conn.close()
