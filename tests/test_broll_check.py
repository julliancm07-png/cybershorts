"""Green-screen / template clips are rejected."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cybershorts import visuals

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


def _make(src: str, out: Path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", "3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)], check=True)


class TagTests(unittest.TestCase):
    def test_junk_tags(self):
        for tags in ("green screen, phone, mockup", "smartphone, chroma key", "Greenscreen", "phone template",
                     "laptop, blank, screen", "hand, phone, copy space"):
            self.assertTrue(visuals.junk_tags(tags), tags)
            self.assertFalse(visuals.tags_ok(tags, None, None), tags)
        for tags in ("hacker, code, computer", "phone, text, message, woman hand", "green, forest"):
            self.assertFalse(visuals.junk_tags(tags), tags)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
class FrameCheckTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_green_screen_rejected(self):
        p = self.d / "g.mp4"
        _make("color=c=0x00D040:s=320x568:r=10", p)
        self.assertEqual(visuals.clip_problem(p), "green screen")

    def test_plain_rejected(self):
        p = self.d / "p.mp4"
        _make("color=c=0x202830:s=320x568:r=10", p)
        self.assertEqual(visuals.clip_problem(p), "plain single-colour clip")

    def test_real_footage_kept(self):
        p = self.d / "r.mp4"
        _make("testsrc2=s=320x568:r=10", p)
        self.assertIsNone(visuals.clip_problem(p))

    def test_garbage_rejected(self):
        p = self.d / "x.mp4"
        p.write_bytes(b"not a video")
        self.assertIsNotNone(visuals.clip_problem(p))


if __name__ == "__main__":
    unittest.main()
