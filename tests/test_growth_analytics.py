import json
import unittest
from unittest import mock

from cybershorts import analytics, youtube


class Cfg:
    def __init__(self, **vals):
        self.vals = vals

    def get(self, k, default=None):
        return self.vals.get(k, default)


def vid(i, series="Daily Cyber Brief", score=8, views=100, pct=50.0, subs=2, ep=1):
    return {"id": "yt%d" % i, "title": "T%d" % i, "views": views, "likes": 1, "comments": 0, "pct": pct,
            "series": series, "consumer_score": score, "episode": ep, "subs": subs}


def described(**kw):
    return dict(vid(1), hook="h", kind="regular", words=10, **kw)


def ana_yt(rows):
    yta = mock.Mock()
    yta.reports.return_value.query.return_value.execute.return_value = {"rows": rows}
    return yta


class DescribeTests(unittest.TestCase):
    def test_describe_new_fields(self):
        d = analytics._describe({"series": "S", "consumer_score": 7, "episode": 3,
                                 "data_json": json.dumps({"script": "Hi.\n\nBody"})})
        self.assertEqual((d["consumer_score"], d["series"], d["episode"]), (7, "S", 3))
        d = analytics._describe({"data_json": "{}"})
        self.assertIsNone(d["consumer_score"])
        self.assertIsNone(d["episode"])

    def test_prompt_lines(self):
        msgs = analytics.build_prompt([described()], [described(consumer_score=None, subs=None, episode=None)])
        user = msgs[1]["content"]
        self.assertIn("consumer=8 | ep=1 | subs=2", user)
        self.assertIn("consumer=? | ep=? | subs=?", user)


class ReportTests(unittest.TestCase):
    cfg = Cfg()

    def test_report_groups(self):
        vids = [vid(1, score=9, views=300, pct=60, subs=3), vid(2, score=2, views=100, pct=30, subs=0),
                vid(3, series="Other", score=8, views=200, pct=None, subs=None)]
        out = analytics.build_report(self.cfg, vids, "")
        self.assertIn("<b>By series</b>", out)
        self.assertIn("Daily Cyber Brief (2): avg 200 views | 7.5 subs/1k views", out)
        self.assertIn("Other (1): avg 200 views | subs n/a", out)
        self.assertIn("&lt;7", out)
        self.assertIn("≥7 (2): avg 250 views | avg retention 60%", out)
        self.assertIn("&lt;7 (1): avg 100 views | avg retention 30%", out)

    def test_empty_groups_omitted(self):
        v = dict(vid(1), series="", consumer_score=None)
        out = analytics.build_report(self.cfg, [v], "")
        self.assertNotIn("By series", out)
        self.assertNotIn("Consumer", out)

    def test_one_consumer_group_only(self):
        out = analytics.build_report(self.cfg, [vid(1, score=9)], "")
        self.assertIn("≥7 (1)", out)
        self.assertNotIn("&lt;7 (", out)

    def test_under_telegram_limit(self):
        vids = [dict(vid(i, series="Series %d %s" % (i, "x" * 60), score=i % 10), title="t" * 100)
                for i in range(60)]
        out = analytics.build_report(self.cfg, vids, "L" * 800)
        self.assertLess(len(out), 4096)


class AnalyticsStatsTests(unittest.TestCase):
    def test_five_columns_with_subs(self):
        yta = ana_yt([["a", 10, 20.5, 55.0, 4]])
        with mock.patch.object(youtube, "get_service", return_value=yta):
            out = youtube.analytics_stats(Cfg(**{"analytics.subscribers": True}), ["a"], "2026-01-01")
        self.assertEqual(out["a"]["subs_gained"], 4)
        self.assertIn("subscribersGained", yta.reports.return_value.query.call_args.kwargs["metrics"])

    def test_four_column_response_parses(self):
        yta = ana_yt([["a", 10, 20.5, 55.0]])
        with mock.patch.object(youtube, "get_service", return_value=yta):
            out = youtube.analytics_stats(Cfg(), ["a"], "2026-01-01")
        self.assertEqual(out["a"], {"views": 10, "avg_view_sec": 20.5, "avg_view_pct": 55.0})

    def test_subscribers_off_not_requested(self):
        yta = ana_yt([["a", 10, 20.5, 55.0]])
        with mock.patch.object(youtube, "get_service", return_value=yta):
            youtube.analytics_stats(Cfg(**{"analytics.subscribers": False}), ["a"], "2026-01-01")
        self.assertNotIn("subscribersGained", yta.reports.return_value.query.call_args.kwargs["metrics"])


if __name__ == "__main__":
    unittest.main()
