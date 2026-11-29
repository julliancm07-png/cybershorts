#!/usr/bin/env python3
"""Offline growth-overlay smoke test: one synthetic Short with hook_text, numbered badge, CTA end card
and promise -> 1080x1920 mp4 via the pipeline's own overlay path; PNG frames saved for inspection."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logging
import os
import subprocess
import tempfile

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

PARAGRAPHS = [
    "Your phone could get a text that looks like it came from your toll agency. "
    "It says you owe a small fee, and the link takes you to a page that copies the real site.",
    "Scammers send these to thousands of people every day. Anyone who enters a card number "
    "there hands it straight to a criminal, and the charge may not show up until weeks later.",
    "Follow so the next scam doesn't catch you off guard.",
]
SCRIPT = "\n\n".join(PARAGRAPHS)
ON_SCREEN_TITLE = "Fake toll texts are everywhere"
HOOK_TEXT = "Your phone could be next"
CTA = "Follow so the next scam doesn't catch you off guard."
SERIES = "Scam of the Week"
EPISODE = 4
KEYWORDS = ["toll", "scam", "card"]
AUDIO_SECONDS = 20.0
FRAME_TIMES = (("frame_0.5.png", 0.5), ("frame_1.5.png", 1.5), ("frame_3.0.png", 3.0))


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=120)


def probe(path: Path) -> tuple[int, int, float]:
    txt = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-show_entries", "format=duration", "-of", "default=nw=1", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout
    info = dict(line.split("=", 1) for line in txt.split() if "=" in line)
    return int(info["width"]), int(info["height"]), float(info["duration"])


def probe_size(path: Path) -> tuple[int, int]:
    txt = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "default=nw=1", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout
    info = dict(line.split("=", 1) for line in txt.split() if "=" in line)
    return int(info["width"]), int(info["height"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="growth_frames", metavar="DIR", help="directory for the PNG frames")
    args = ap.parse_args(argv)
    tmp = tempfile.TemporaryDirectory()
    os.environ["APP_DIR"] = tmp.name  # keep data/ out of the repo
    from cybershorts import captions, growth, pipeline, render
    from cybershorts.config import load

    cfg = load()
    work = cfg.path("work")
    brand = cfg.path("brand")
    brand.mkdir(parents=True, exist_ok=True)

    logo = brand / "logo.png"
    ff("-f", "lavfi", "-i", "color=c=0xFF2D55:s=300x300", "-vf", "drawbox=x=60:y=60:w=180:h=180:color=white:t=fill",
       "-frames:v", "1", str(logo))
    wav = work / "growth_tone.wav"
    ff("-f", "lavfi", "-i", f"sine=frequency=220:duration={AUDIO_SECONDS}", "-ar", "22050", "-ac", "1", str(wav))

    # Evenly timed words across the whole narration (no real TTS needed).
    tokens = [t for t in SCRIPT.split() if captions._norm(t)]
    per = AUDIO_SECONDS / len(tokens)
    words = [(i * per, (i + 1) * per, t) for i, t in enumerate(tokens)]
    beats = captions.beat_times(words, SCRIPT, AUDIO_SECONDS)
    assert len(beats) == 3 and beats[0] == 0.0, beats
    chunks = captions.chunk_words(words, int(cfg.get("captions.words_per_chunk", 3)))

    # Same overlay path as pipeline.render_draft: badge/hook/cta/promise come from _overlay_kwargs.
    item = growth.series_item(cfg, SERIES)
    assert item is not None, "series %r missing from config" % SERIES
    data = {"series": SERIES, "episode": EPISODE, "hook_text": HOOK_TEXT, "cta": CTA,
            "promise": cfg.get("channel.promise", "")}
    extra = pipeline._overlay_kwargs(cfg, data)
    assert extra.get("badge") == growth.badge_text(cfg, item, EPISODE) == "SCAM OF THE WEEK #4", extra
    assert extra.get("hook_text") == HOOK_TEXT and extra.get("cta") == CTA and extra.get("promise"), extra

    duration = AUDIO_SECONDS + render.PAD_SECONDS
    ass = work / "growth_render.ass"
    captions.write_ass(chunks, cfg, ON_SCREEN_TITLE, cfg.get("channel.handle", "@cybershorts"),
                       duration, ass, words=words, keywords=KEYWORDS, beats=beats, **extra)
    ass_text = ass.read_text(encoding="utf-8")
    # The hook is wrapped with ASS \N line breaks, so compare with those turned into spaces.
    assert HOOK_TEXT.upper() in ass_text.replace("\\N", " ") and "Style: Hook" in ass_text, \
        "hook text missing from ASS"
    assert "SCAM OF THE WEEK #4" in ass_text, "numbered badge missing from ASS"

    # Plain background (no b-roll): the overlays are what this test is about.
    out = cfg.path("videos", "growth_render.mp4")
    render.render(cfg, wav, ass, None, out, beats=beats)
    w, h, dur = probe(out)
    assert (w, h) == (1080, 1920), "bad size %dx%d" % (w, h)
    assert abs(dur - duration) < 0.35, "duration %.2f, expected ~%.2f" % (dur, duration)

    frames_dir = Path(args.out)
    frames_dir.mkdir(parents=True, exist_ok=True)
    frame_end_t = beats[-1] + 0.6
    frames = list(FRAME_TIMES) + [("frame_end.png", frame_end_t)]
    for name, t in frames:
        target = frames_dir / name
        ff("-ss", f"{t:.2f}", "-i", str(out), "-frames:v", "1", str(target))
        fw, fh = probe_size(target)
        assert (fw, fh) == (1080, 1920), "%s: bad size %dx%d" % (name, fw, fh)
        assert target.stat().st_size > 1000, "%s missing or empty" % name
        print("frame %s t=%.2fs %dx%d %s" % (name, t, fw, fh, target.resolve()))

    print("OK %dx%d %.2fs (expected ~%.2f); badge=%r hook=%r cta end card at %.2fs; %d frames in %s"
          % (w, h, dur, duration, extra["badge"], HOOK_TEXT, beats[-1], len(frames), frames_dir.resolve()))
    tmp.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
