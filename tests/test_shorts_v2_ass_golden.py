"""Golden files for the Shorts v2 ASS output (scenes + Worry Meter).

Two sets: ``shorts_v2_static/`` is the motion-off output (``shorts_v2.motion: false``) and is never regenerated;
``shorts_v2/`` is the output with the config as loaded (motion on) and is regenerated with REGEN_SHORTS_V2_GOLDEN=1.
"""
import copy
import os
import tempfile
import unittest
from pathlib import Path

FIX = Path(__file__).parent / "fixtures" / "shorts_v2"
STATIC = Path(__file__).parent / "fixtures" / "shorts_v2_static"
CARD = {"cve_id": "CVE-2025-12345", "cvss": 9.8, "severity": "Critical", "products": ["Acme VPN", "Acme Edge"],
        "exploited": True, "patch_available": True}
SCAM = {"type": "scam", "channel": "sms", "sender": "Toll Services", "body": "Final notice: you owe $4.15 in unpaid "
        "tolls. Pay today to avoid a $50 late fee: {link}", "flags": ["Urgent deadline", "Tiny amount", "Strange link"],
        "s": 3.0, "e": 7.5}
STAT = {"type": "stat", "value": "10,000", "label": "fake toll texts reported", "context": "in one week",
        "s": 8.5, "e": 11.5}
FLOW = {"type": "flow", "title": "How the attack works", "nodes": [
    {"label": "Phishing email", "sub": "fake invoice"}, {"label": "Macro runs"}, {"label": "Data stolen", "sub": "to a server"}],
    "arrows": ["opens file", "silently"], "fixed_in": "3.2.1", "s": 12.5, "e": 17.0}
TERM = {"type": "terminal", "title": "Check your version", "lines": [
    {"kind": "cmd", "text": "acme --version"}, {"kind": "out", "text": "Acme VPN 3.1.0"},
    {"kind": "alert", "text": "VULNERABLE: update now"}], "s": 18.0, "e": 22.0}
HEAD = {"type": "headline", "text": "Hackers hit 40 hospitals overnight", "s": 23.0, "e": 25.5}
CVE = {"type": "cve", "card": CARD, "s": 26.0, "e": 30.0}
WORRY = {"level": 3, "label": "Common scam, costs you if you click",
         "action": "Delete the text. Pay tolls only on the official toll site.", "s": 31.0, "e": 35.5}


def _words(n, step=0.65):
    return [(i * step, (i + 1) * step, f"w{i}") for i in range(n)]


class ShortsV2AssGolden(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        from cybershorts import captions
        from cybershorts.config import load
        self.c = captions
        self.cfg = load()
        self.words = _words(60)
        self.chunks = captions.chunk_words(self.words, 3)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def cases(self, cfg):
        b, ch, w = self.c.build_ass, self.chunks, self.words
        common = dict(words=w, keywords=["w3"], beats=[0.0, 2.0, 16.0, 30.0, 36.0], badge="SCAM OF THE WEEK #4",
                      hook_text="Fake toll texts are back")
        return {
            "v2_all_scenes": lambda: b(ch, cfg, "Fake toll texts", "@me", 40.0, **common,
                                       scenes=[SCAM, STAT, FLOW, TERM, HEAD, CVE], worry=WORRY),
            "v2_meter_only": lambda: b(ch, cfg, "Fake toll texts", "@me", 40.0, **common, worry=WORRY),
            "v2_scam_email_no_action": lambda: b(
                ch, cfg, "Fake toll texts", "@me", 40.0, **common,
                scenes=[dict(SCAM, channel="email", subject="Unpaid toll", flags=["Urgent deadline"])],
                worry=dict(WORRY, action="")),
        }

    def test_golden_static(self):
        # Motion off must reproduce the pre-motion v2 bytes. These fixtures are never regenerated.
        cfg = copy.deepcopy(self.cfg)
        cfg.raw["shorts_v2"]["motion"] = False
        for name, fn in self.cases(cfg).items():
            with self.subTest(case=name):
                got = fn()
                self.assertEqual(got, (STATIC / f"{name}.ass").read_bytes().decode("utf-8"))

    def test_golden_motion(self):
        # Config as loaded (motion on). Regenerate only with REGEN_SHORTS_V2_GOLDEN=1.
        regen = os.environ.get("REGEN_SHORTS_V2_GOLDEN") == "1"
        for name, fn in self.cases(self.cfg).items():
            with self.subTest(case=name):
                got = fn()
                path = FIX / f"{name}.ass"
                if regen:
                    path.write_text(got, encoding="utf-8", newline="")
                self.assertEqual(got, path.read_bytes().decode("utf-8"))

    def test_write_ass_matches(self):
        out = Path(self._tmp.name) / "x.ass"
        common = dict(words=self.words, keywords=["w3"], beats=[0.0, 2.0, 16.0, 30.0, 36.0],
                      badge="SCAM OF THE WEEK #4", hook_text="Fake toll texts are back")
        self.c.write_ass(self.chunks, self.cfg, "Fake toll texts", "@me", 40.0, out, **common, worry=WORRY)
        self.assertEqual(out.read_bytes(), (FIX / "v2_meter_only.ass").read_bytes())


if __name__ == "__main__":
    unittest.main()
