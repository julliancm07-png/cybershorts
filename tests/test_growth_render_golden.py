"""Render goldens for Growth v1.

Old ffmpeg/ASS goldens (tests/fixtures/ffmpeg_golden/*.json, never regenerated) must come out
byte-identical with every growth switch on and with every switch off. The new golden
growth_series.json covers a numbered-series draft with hook_text, CTA and promise.
Regenerate only the new one with REGEN_GROWTH_GOLDEN=1.
"""
import json
import os
import unittest

from tests.test_sound_regression import CASES, FIX, run_case

GROWTH_DATA = {
    "series": "Daily Cyber Brief", "on_screen_title": "Update your phone",
    "youtube_title": "Update your phone #Shorts", "youtube_title_base": "Update your phone #Shorts",
    "description": "Phones need an update.", "description_base": "Phones need an update.",
    "hook_text": "Update your phone today", "cta": "Follow so you hear about the next one first.",
    "promise": "Cyber news that actually affects you, in under a minute.",
}


def all_on(cfg):
    r = cfg.raw
    r.setdefault("series", {})["episodes"] = True
    r.setdefault("captions", {})["hook_text"] = True
    r.setdefault("channel", {}).update({"cta": True, "promise_in_metadata": True, "promise_on_end_card": True})
    r.setdefault("news", {})["audience"] = "consumer"
    r.setdefault("llm", {})["consumer_angle"] = True


def all_off(cfg):
    r = cfg.raw
    r.setdefault("series", {})["episodes"] = False
    r.setdefault("captions", {})["hook_text"] = False
    r.setdefault("channel", {}).update({"cta": False, "promise": "", "promise_in_metadata": False,
                                        "promise_on_end_card": False})
    r.setdefault("news", {})["audience"] = "pro"
    r.setdefault("llm", {})["consumer_angle"] = False


class OldGoldensUnchanged(unittest.TestCase):
    def check(self, tweak, label):
        for name in CASES:
            with self.subTest(case=name, switches=label):
                got = run_case(name, tweak)
                want = json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))
                self.assertEqual(got["argv"], want["argv"])
                self.assertEqual(got["ass"], want["ass"])

    def test_switches_on(self):
        self.check(all_on, "on")

    def test_switches_off(self):
        self.check(all_off, "off")


class GrowthSeriesGolden(unittest.TestCase):
    def test_new_golden(self):
        got = run_case("regular_beats", all_on, data=GROWTH_DATA)
        path = FIX / "growth_series.json"
        payload = {"case": "growth_series", **got}
        if os.environ.get("REGEN_GROWTH_GOLDEN") == "1":
            path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        self.assertTrue(path.exists(), "missing golden; run with REGEN_GROWTH_GOLDEN=1")
        want = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(got["argv"], want["argv"])
        self.assertEqual(got["ass"], want["ass"])

    def test_golden_shows_growth_overlays(self):
        ass = run_case("regular_beats", all_on, data=GROWTH_DATA)["ass"]
        self.assertIn("DAILY CYBER BRIEF #1", ass)
        self.assertIn("UPDATE YOUR", ass)
        self.assertIn("Follow", ass)
        self.assertIn("in under a minute", ass)

    def test_switches_off_at_render_gives_plain_render(self):
        """Growth fields in the draft are ignored when their switches are off (checked at render)."""
        plain = run_case("regular_beats", all_off, data={"on_screen_title": GROWTH_DATA["on_screen_title"]})
        got = run_case("regular_beats", all_off, data=GROWTH_DATA)
        self.assertEqual(got["argv"], plain["argv"])
        self.assertEqual(got["ass"], plain["ass"])


if __name__ == "__main__":
    unittest.main()
