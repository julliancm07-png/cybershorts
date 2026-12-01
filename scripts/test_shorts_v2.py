#!/usr/bin/env python3
"""Offline smoke render for Shorts v2: a 30 s 1080x1920 clip with scenes, a Worry Meter, a hook and a CTA,
cut every 2.5 s with punch-ins. Writes the ASS file, the MP4 and review frames into --out.

Needs ffmpeg/ffprobe and the cybershorts dependencies. No API keys and no network."""
import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

TOTAL = 30.0
CUT_EVERY = 2.5
PUNCH = 1.08
FRAME_TIMES = [1.0, 3.6, 5.2, 10.5, 15.5, 22.5, 28.0]
# Motion review frames: (anchor, offset in s) -> seconds from the scene start (s) or end (e).
MOTION_POINTS = [("s", 0.10), ("s", 0.25), ("s", 0.50), ("e", -0.20), ("e", -0.05)]
# Preview: the scam clip and the meter clip, back to back, at 720x1280.
PREVIEW_CLIPS = [(2.5, 8.5), (19.5, 26.5)]

# Five paragraphs: hook, what happened, why it matters, action, CTA. Beats are the paragraph starts.
PARAGRAPHS = [
    "A fake toll text is hitting phones across Maine this week.",
    "Scammers send a text that says an unpaid toll is due and push drivers to a fake payment page.",
    "Victims lost an average of $4.15 per message, based on 10,000 reports.",
    "Check your toll account by opening the official app yourself, never through the text.",
    "Follow for one cyber threat every day.",
]
BEATS = [0.0, 4.0, 10.0, 16.0, 22.0]

# Scene dicts follow the plan schema (same fields as the recap scenes).
SCENES = [
    {"type": "scam", "s": 3.0, "e": 7.5, "channel": "sms", "sender": "Unknown sender",
     "body": "Your toll is overdue. Pay now at {link} to avoid a fine.", "flags": ["Urgent tone", "Fake link"]},
    {"type": "stat", "s": 9.0, "e": 12.0, "value": "$4.15", "label": "Average loss per message",
     "context": "Based on 10,000 reports"},
    {"type": "flow", "s": 13.5, "e": 18.0, "title": "How the scam works",
     "nodes": [{"label": "Fake text", "sub": "Urgent toll notice"},
               {"label": "Fake page", "sub": "Asks for card details"},
               {"label": "Card stolen", "sub": "Charges follow"}]},
]
WORRY = {"level": 3, "label": "Fake toll texts are spreading fast",
         "action": "Do not tap toll links; open the official app instead", "s": 20, "e": 26}


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, timeout=300)


def make_inputs(out: Path) -> tuple[Path, Path]:
    clip = out / "clip.mp4"
    wav = out / "tone.wav"
    ff("-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30", "-t", str(TOTAL),
       "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip))
    ff("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", str(TOTAL),
       "-ac", "2", str(wav))
    return clip, wav


def make_words(captions_mod):
    """Even word timing per paragraph, over the beat spans."""
    words = []
    for i, text in enumerate(PARAGRAPHS):
        start = BEATS[i]
        end = BEATS[i + 1] if i + 1 < len(BEATS) else TOTAL - 4.0
        words.extend(captions_mod.spread_words(text, start, end))
    return words


def extract_frames(mp4: Path, out: Path) -> list[Path]:
    paths = []
    for n, t in enumerate(FRAME_TIMES, 1):
        dst = out / f"f_{n:02d}.png"
        ff("-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1", str(dst))
        paths.append(dst)
    return paths


def extract_motion_frames(mp4: Path, out: Path, name: str, s: float, e: float) -> list[Path]:
    paths = []
    for anchor, off in MOTION_POINTS:
        t = (s if anchor == "s" else e) + off
        dst = out / f"m_{name}_{anchor}{off:+.2f}.png"
        ff("-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1", str(dst))
        paths.append(dst)
    return paths


def write_preview(mp4: Path, out: Path) -> Path:
    """Scam clip + meter clip, concatenated at 720x1280, as in PLAN-shorts-v2-motion.md Goal 4."""
    (a0, a1), (b0, b1) = PREVIEW_CLIPS
    fc = (f"[0:v]trim={a0}:{a1},setpts=PTS-STARTPTS[a];[0:v]trim={b0}:{b1},setpts=PTS-STARTPTS[b];"
          "[a][b]concat=n=2:v=1,scale=720:1280[v]")
    dst = out / "preview.mp4"
    ff("-i", str(mp4), "-filter_complex", fc, "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast",
       "-crf", "26", "-movflags", "+faststart", str(dst))
    return dst


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="/tmp/sv2", help="output directory (default /tmp/sv2)")
    parser.add_argument("--preview", action="store_true", help="also write preview.mp4 (scam + meter, 720x1280)")
    parser.add_argument("--no-motion", action="store_true", help="shorts_v2.motion false (static graphics, no blur)")
    parser.add_argument("--no-blur", action="store_true", help="shorts_v2.blur_behind false")
    args = parser.parse_args()

    # Imported here so the script can be compiled before the other agents finish their APIs.
    from cybershorts import captions, config, render, shorts_scenes

    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    cfg = config.load()
    if args.no_motion:
        cfg.raw.setdefault("shorts_v2", {})["motion"] = False
    if args.no_blur:
        cfg.raw.setdefault("shorts_v2", {})["blur_behind"] = False
    # Blur follows the motion/blur switches: no windows when either is off.
    blur = None if (args.no_motion or args.no_blur) else shorts_scenes.blur_windows(SCENES, WORRY)
    clip, wav = make_inputs(out)
    words = make_words(captions)
    chunks = captions.chunk_words(words, 3)
    worry = dict(WORRY)
    cuts = []
    t = CUT_EVERY
    while t < TOTAL:
        cuts.append(round(t, 2))
        t += CUT_EVERY

    ass_path = out / "sv2.ass"
    ass_text = captions.build_ass(
        chunks, cfg, "Fake toll texts", "@cyber_news", TOTAL,
        words=words, beats=BEATS, badge="NEW", hook_text="Fake toll texts are hitting Maine",
        cta="Follow for more", promise="One cyber threat every day",
        scenes=[dict(s) for s in SCENES], worry=worry,
    )
    ass_path.write_text(ass_text, encoding="utf-8")

    mp4 = out / "sv2.mp4"
    render_started = time.perf_counter()
    render.render(cfg, wav, ass_path, [clip], mp4, beats=BEATS, cuts=cuts, punch_scale=PUNCH,
                  blur_windows=blur)
    render_time = time.perf_counter() - render_started

    duration = render.probe_duration(mp4)
    frames = extract_frames(mp4, out)
    scam = next(sc for sc in SCENES if sc["type"] == "scam")
    motion_frames = extract_motion_frames(mp4, out, "scam", float(scam["s"]), float(scam["e"]))
    motion_frames += extract_motion_frames(mp4, out, "meter", float(WORRY["s"]), float(WORRY["e"]))
    preview = write_preview(mp4, out) if args.preview else None
    wall = time.perf_counter() - started
    print(f"video: {mp4}")
    print(f"duration: {duration:.2f} s")
    print(f"frames: {', '.join(str(p) for p in frames)}")
    print(f"motion frames: {', '.join(str(p) for p in motion_frames)}")
    if preview:
        print(f"preview: {preview}")
    print(f"render time: {render_time:.1f} s")
    print(f"wall time: {wall:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
