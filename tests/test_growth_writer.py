"""Growth v1 writer: consumer prompts, hook_text, CTA validation/rotation, switches-off parity."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASELINE = Path(__file__).parent / "fixtures" / "growth_writer_baseline.json"


class GrowthWriterBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import config, writer

        self.w = writer
        self.cfg = config.load()
        self.cfg.raw.setdefault("llm", {})["fact_check_model"] = "fc/model"
        self.story = {"title": "Phone flaw", "summary": "Sum", "url": "http://x/a", "source": "Src"}
        self.sign_off = self.cfg.get("channel.sign_off", "")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def switches(self, *, audience="consumer", angle=True, hook=True, cta=True, **extra):
        r = self.cfg.raw
        r.setdefault("news", {})["audience"] = audience
        r.setdefault("llm", {})["consumer_angle"] = angle
        r.setdefault("captions", {})["hook_text"] = hook
        ch = r.setdefault("channel", {})
        ch["cta"] = cta
        ch.update(extra)

    def off(self):
        self.switches(audience="pro", angle=False, hook=False, cta=False)

    def run_write(self, raw, story=None, **kw):
        seen = []

        def fake(cfg, messages, **k):
            seen.append([m["content"] for m in messages])
            return json.dumps(raw)

        with mock.patch.object(self.w, "chat", fake):
            out = self.w.write_script(self.cfg, story or self.story, **kw)
        return out, seen[0]

    @staticmethod
    def raw(**kw):
        d = {"on_screen_title": "Big flaw hits", "script": "Hook here.\n\nBody text.\n\nMore body.",
             "hashtags": ["a", "b"]}
        d.update(kw)
        return d


class SwitchesOffParity(GrowthWriterBase):
    def test_everything_identical_to_baseline_when_off(self):
        base = json.loads(BASELINE.read_text())
        self.off()
        # pick_story
        cands = [{"source": "A", "title": "One"}, {"source": "B", "title": "Two"},
                 {"source": "", "title": "Three"}]
        seen = []

        def fake(cfg, messages, **k):
            seen.append([m["content"] for m in messages])
            return json.dumps({"index": 1})

        with mock.patch.object(self.w, "chat", fake):
            ret = self.w.pick_story(self.cfg, cands, ["old a", "old b"])
        self.assertEqual(ret, base["pick"]["ret"])
        self.assertEqual(seen, base["pick"]["prompts"])
        # write_script
        s2 = {"title": "Flaw CVE-2026-1234 exploited", "summary": "S", "url": "http://x/b",
              "source": "Src2", "article": "Long article text."}
        opts = [{"name": "Patch This Now", "hashtag": "PatchThisNow", "badge": "PATCH",
                 "match": "patch", "guidance": "Name the fix."}]
        raw = {"on_screen_title": "Big flaw hits", "script": "Hook here.\n\nBody text.\n\nMore body.",
               "hashtags": ["a", "b"], "series": "Patch This Now", "alt_hooks": ["Alt one."],
               "first_comment": "Did you patch?", "keywords": ["flaw"],
               "data_card": {"cve_id": "CVE-2026-1234"},
               "hook_text": "IGNORED", "cta": "Follow me."}
        s1 = {"title": "Phone flaw", "summary": "Sum", "url": "http://x/a", "source": "Src"}
        for case, (story, kw) in zip(base["write"], [(s1, {}),
                                                     (s2, {"series_options": opts, "breaking": True})]):
            out, prompts = self.run_write(raw, story, **kw)
            self.assertEqual(prompts, case["prompts"])
            self.assertEqual(json.loads(json.dumps(out, sort_keys=True)), case["result"])
            self.assertNotIn("hook_text", out)
            self.assertNotIn("cta", out)
        # fact_check
        seen = []

        def fake_fc(cfg, messages, **k):
            seen.append(messages[0]["content"])
            return json.dumps({"issues": []})

        data = {"on_screen_title": "T", "script": "A.\n\nFollow for daily cyber news.", "description": "D"}
        with mock.patch.object(self.w, "chat", fake_fc):
            self.w.fact_check(self.cfg, s2, data)
        self.assertEqual(seen, base["fact"])

    def test_validate_script_unchanged_for_existing_callers(self):
        out = self.w.validate_script({"on_screen_title": "T", "script": "Patch now."},
                                     {"url": "http://x"}, self.cfg)
        self.assertTrue(out["script"].endswith(self.sign_off))
        self.assertNotIn("series", out)


class PickStory(GrowthWriterBase):
    def cands(self):
        return [{"source": "A", "title": "One", "consumer_score": 8, "affects": "iPhone users"},
                {"source": "B", "title": "Two", "consumer_score": 2},
                {"source": "C", "title": "Three"}]

    def prompt(self, **kw):
        seen = []

        def fake(cfg, messages, **k):
            seen.append(messages[0]["content"])
            return '{"index": 1}'

        with mock.patch.object(self.w, "chat", fake):
            idx = self.w.pick_story(self.cfg, self.cands(), ["r"], **kw)
        return idx, seen[0]

    def test_consumer_prompt_lines(self):
        self.switches()
        idx, p = self.prompt()
        self.assertEqual(idx, 1)
        self.assertIn("regular people", p)
        self.assertIn("0. [A] [relevance 8/10 · affects: iPhone users] One", p)
        self.assertIn("1. [B] [relevance 2/10] Two", p)
        self.assertIn("2. [C] Three", p)
        self.assertNotIn("IT pros", p)

    def test_pro_prompt_unchanged_and_audience_override(self):
        self.switches()
        _, p = self.prompt(audience="pro")
        self.assertIn("IT professionals", p)
        self.assertNotIn("relevance", p)
        self.switches(audience="pro")
        _, p = self.prompt()
        self.assertIn("0. [A] One", p)
        _, p = self.prompt(audience="mixed")
        self.assertIn("regular people", p)


class WritePrompts(GrowthWriterBase):
    def test_consumer_angle_prompt(self):
        self.switches()
        story = dict(self.story, affects="Android users")
        _, (system, user) = self.run_write(self.raw(), story)
        self.assertIn("regular person, not an IT pro", system)
        self.assertIn("Likely affected (hint, not a fact): Android users", user)
        self.assertIn("never invent a consumer impact", user)
        self.assertIn("ONE concrete action", user)
        self.assertIn('ending with your "cta" as its own final paragraph', user)
        self.assertNotIn(f'ending with exactly: "{self.sign_off}"', user)
        self.assertIn("Facts: use ONLY what is in the provided title", system)
        self.assertIn('"hook_text"', user)
        self.assertIn('"cta"', user)

    def test_new_keys_gated_individually(self):
        self.switches(angle=False, hook=True, cta=False)
        _, (system, user) = self.run_write(self.raw())
        self.assertIn('"hook_text"', user)
        self.assertNotIn('- "cta"', user)
        self.assertNotIn("regular person", system)
        self.assertIn(f'ending with exactly: "{self.sign_off}"', user)
        self.switches(angle=True, hook=False, cta=True)
        _, (system, user) = self.run_write(self.raw())
        self.assertNotIn('"hook_text"', user)
        self.assertIn('- "cta"', user)

    def test_pro_audience_disables_angle_even_if_switch_on(self):
        self.switches(audience="pro", angle=True, hook=False, cta=False)
        _, (system, user) = self.run_write(self.raw(), dict(self.story, affects="X"))
        self.assertNotIn("regular person", system)
        self.assertNotIn("Likely affected", user)

    def test_do_not_reuse_last_cta(self):
        self.switches()
        _, (_, user) = self.run_write(self.raw(), last_cta="Follow for more.")
        self.assertIn('Do not reuse: "Follow for more."', user)
        _, (_, user) = self.run_write(self.raw())
        self.assertNotIn("Do not reuse", user)


class CtaAndHook(GrowthWriterBase):
    def setUp(self):
        super().setUp()
        self.switches()
        self.cfg.raw["channel"]["ctas"] = ["Follow one.", "Follow two.", "Follow three."]

    def test_valid_cta_and_hook_text_applied_to_script_and_voice(self):
        cta = "Follow so the next scam doesn't catch you."
        raw = self.raw(script="[curious] Hook here.\n\nBody text.\n\nFollow for daily cyber news.",
                       hook_text="Your phone needs this update", cta=cta)
        with mock.patch("cybershorts.tags.tags_supported", return_value=True):
            out, _ = self.run_write(raw)
        self.assertEqual(out["hook_text"], "Your phone needs this update")
        self.assertEqual(out["cta"], cta)
        self.assertEqual(out["script"].split("\n\n")[-1], cta)
        self.assertEqual(out["voice_script"].split("\n\n")[-1], cta)
        self.assertIn("[curious]", out["voice_script"])
        self.assertNotIn(self.sign_off, out["script"])

    def test_cta_invalid_variants_fall_back(self):
        bad = ["Follow " + "x" * 90, "Subscribe for more.", "Follow us at http://a.com/x",
               "Follow example.com today", "Follow #cyber", "Follow @me", "", None]
        for b in bad:
            out, _ = self.run_write(self.raw(cta=b))
            self.assertEqual(out["cta"], "Follow one.", b)
            self.assertEqual(out["script"].split("\n\n")[-1], "Follow one.")

    def test_cta_equal_to_last_rotates(self):
        out, _ = self.run_write(self.raw(cta="Follow one!"), last_cta="Follow one.")
        self.assertEqual(out["cta"], "Follow two.")
        out, _ = self.run_write(self.raw(cta="Follow x."), last_cta="Follow three.")
        self.assertEqual(out["cta"], "Follow x.")
        out, _ = self.run_write(self.raw(cta=None), last_cta="Follow three.")
        self.assertEqual(out["cta"], "Follow one.")

    def test_six_drafts_never_repeat_consecutively(self):
        last, seen = None, []
        for _ in range(6):
            out, _ = self.run_write(self.raw(cta="bad"), last_cta=last)
            last = out["cta"]
            seen.append(last)
        self.assertTrue(all(a != b for a, b in zip(seen, seen[1:])), seen)
        self.assertEqual(seen[:4], ["Follow one.", "Follow two.", "Follow three.", "Follow one."])

    def test_single_configured_cta_returns_it(self):
        self.cfg.raw["channel"]["ctas"] = ["Follow one."]
        self.assertEqual(self.w.choose_cta(self.cfg, None, "Follow one."), "Follow one.")

    def test_empty_list_uses_sign_off(self):
        self.cfg.raw["channel"]["ctas"] = []
        out, _ = self.run_write(self.raw(cta="nope"))
        self.assertEqual(out["cta"], self.sign_off)
        self.assertEqual(out["script"].split("\n\n")[-1], self.sign_off)

    def test_cta_appended_when_last_paragraph_is_content(self):
        t = self.w.apply_cta("Hook.\n\nBody without the word.", "Follow me.", "Bye.")
        self.assertEqual(t, "Hook.\n\nBody without the word.\n\nFollow me.")
        t = self.w.apply_cta("Hook.\n\nSee you.", "Follow me.", "See you.")
        self.assertEqual(t, "Hook.\n\nFollow me.")
        self.assertEqual(self.w.apply_cta("Hook.", "", "x"), "Hook.")

    def test_voice_script_dropped_when_identical(self):
        out, _ = self.run_write(self.raw(cta="Follow me."))
        self.assertNotIn("voice_script", out)

    def test_hook_text_cleaning(self):
        c = self.w.clean_hook_text
        self.assertEqual(c("  Update your iPhone now  ", 7), "Update your iPhone now")
        self.assertEqual(c("One two three four five six seven eight", 7), "")
        self.assertEqual(c("Patch now #cyber", 7), "")
        self.assertEqual(c("Visit example.com", 7), "")
        self.assertEqual(c("Patch now \U0001F6A8", 7), "Patch now")
        self.assertEqual(c("", 7), "")
        self.assertEqual(c(None, 7), "")
        self.assertEqual(c("Eight words is fine at limit ok", 8), "Eight words is fine at limit ok")

    def test_hook_text_key_absent_when_invalid(self):
        out, _ = self.run_write(self.raw(hook_text="a b c d e f g h i"))
        self.assertNotIn("hook_text", out)

    def test_switch_off_individually(self):
        self.switches(cta=False)
        out, _ = self.run_write(self.raw(hook_text="Short hook", cta="Follow me."))
        self.assertEqual(out["hook_text"], "Short hook")
        self.assertNotIn("cta", out)
        self.assertTrue(out["script"].endswith(self.sign_off))
        self.switches(hook=False)
        out, _ = self.run_write(self.raw(hook_text="Short hook", cta="Follow me."))
        self.assertNotIn("hook_text", out)
        self.assertEqual(out["cta"], "Follow me.")

    def test_hooks_list_unaffected(self):
        out, _ = self.run_write(self.raw(alt_hooks=["Alt one."], cta="Follow me."))
        self.assertEqual(out["hooks"][0], "Hook here.")


class ValidateDefaultSeries(GrowthWriterBase):
    def test_default_series_used_when_no_match(self):
        dflt = {"name": "Daily Cyber Brief", "hashtag": "DailyCyberBrief"}
        out = self.w.validate_script({"on_screen_title": "T", "script": "Hi.", "hashtags": ["a", "b", "c"]},
                                     {"url": "http://x"}, self.cfg, default_series=dflt)
        self.assertEqual(out["series"], "Daily Cyber Brief")
        self.assertEqual(out["hashtags"][0], "DailyCyberBrief")

    def test_matched_option_beats_default(self):
        opts = [{"name": "Patch", "hashtag": "Patch"}]
        dflt = {"name": "Daily", "hashtag": "Daily"}
        out = self.w.validate_script({"on_screen_title": "T", "script": "Hi.", "series": "patch"},
                                     {"url": "http://x"}, self.cfg, series_options=opts, default_series=dflt)
        self.assertEqual(out["series"], "Patch")


class FactCheckGrowth(GrowthWriterBase):
    def prompt_for(self, data):
        seen = []

        def fake(cfg, messages, **k):
            seen.append(messages[0]["content"])
            return '{"issues": []}'

        with mock.patch.object(self.w, "chat", fake):
            self.w.fact_check(self.cfg, self.story, data)
        return seen[0]

    def test_receives_cta_and_hook_text(self):
        data = {"on_screen_title": "T", "script": "A.", "description": "D",
                "hook_text": "Update now", "cta": "Follow so you know."}
        p = self.prompt_for(data)
        self.assertIn("hook_text: Update now", p)
        self.assertIn('the sign-off is: "Follow so you know."', p)
        self.assertNotIn(self.sign_off, p)

    def test_falls_back_to_configured_sign_off(self):
        p = self.prompt_for({"on_screen_title": "T", "script": "A.", "description": "D"})
        self.assertIn(f'the sign-off is: "{self.sign_off}"', p)
        self.assertNotIn("hook_text:", p)


if __name__ == "__main__":
    unittest.main()
