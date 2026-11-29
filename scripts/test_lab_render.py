#!/usr/bin/env python3
"""Offline smoke test of the Lab render chain with real ffmpeg (no network, whisper mocked).

Synthesises a 60 s 1440p60 'screen recording' (testsrc2 + drawtext terminal lines, still stretches) with
speech-like AM sine bursts over a noise floor, separated by 0.5 / 1.5 / 4 s silences (the 4 s one while the
picture moves), then runs: probe -> audio clean -> silence/freeze -> cut plan -> audio cut -> mix -> cards ->
final encode -> thumbnail -> SRT -> preview, and checks size, fps, duration, frame count, A/V drift and that
the silence over on-screen motion was kept. Prints per-stage wall time, peak child RSS and an 8-minute
extrapolation. PNGs go to --out.
"""
import argparse
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SRC_SECONDS = 60.0
# (start, end) of each silence in the synthetic recording
SILENCES = [(6.0, 6.5), (14.0, 15.5), (30.0, 34.0), (44.0, 48.0)]
STATIC = [(12.5, 17.0), (42.0, 50.0)]     # picture does not move here; 30-34 s is a silence WITH motion
MOTION_SILENCE = (30.0, 34.0)


def ff(*args: str) -> None:
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], capture_output=True, text=True,
                       timeout=600)
    if r.returncode:
        raise RuntimeError(r.stderr[-1500:])


def probe_json(path: Path, entries: str, stream: str = "v:0") -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", entries,
                          "-of", "default=nw=1", str(path)], capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in out.split() if "=" in line)


def make_source(path: Path) -> None:
    gate = "+".join(f"between(t,{a},{b})" for a, b in _speech_spans())
    voice = f"aevalsrc='0.35*sin(2*PI*180*t)*(0.55+0.45*sin(2*PI*4*t))*({gate})':s=48000:d={SRC_SECONDS}"
    lines = ",".join(
        f"drawtext=font=DejaVuSansMono:fontsize=34:fontcolor=0x7AE05A:x=40:y={60 + 46 * i}:"
        f"text='lab$ nmap -sV 10.0.{i}.%{{eif\\:floor(t)\\:d}}  PORT STATE SERVICE {i}'" for i in range(8))
    chain = f"testsrc2=s=2560x1440:r=60:d={SRC_SECONDS},{lines}[m0]"
    for i, (a, b) in enumerate(STATIC):
        chain += (f";[m{i}]split[x{i}][y{i}];[x{i}][y{i}]freezeframes=first={int(a * 60)}:last={int(b * 60) - 1}:"
                  f"replace={int(a * 60)}[m{i + 1}]")
    vf = f"{chain};[m{len(STATIC)}]format=yuv420p[v]"
    ff("-f", "lavfi", "-i", voice, "-f", "lavfi", "-i", f"anoisesrc=d={SRC_SECONDS}:a=0.001:c=pink:r=48000",
       "-filter_complex", vf + ";[0:a][1:a]amix=inputs=2:normalize=0[a]", "-map", "[v]", "-map", "[a]",
       "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-c:a", "aac", "-b:a", "128k", "-t", str(SRC_SECONDS),
       str(path))


def _speech_spans():
    spans, pos = [], 0.0
    for a, b in SILENCES:
        spans.append((pos, a))
        pos = b
    spans.append((pos, SRC_SECONDS))
    return spans


def synth_kit(d: Path) -> dict:
    kit = {}
    for name, freq, dur in (("theme", 330, 4), ("sting", 523, 3), ("bed", 110, 5)):
        p = d / f"{name}.wav"
        ff("-f", "lavfi", "-i", f"sine=f={freq}:d={dur}", "-ar", "48000", "-ac", "2", str(p))
        kit[name] = p
    return kit


def still_at(video: Path, t: float, out: Path) -> None:
    ff("-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-update", "1", str(out))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="/tmp/lab_frames", help="directory for the PNG/JPG frames")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    tmp = tempfile.TemporaryDirectory()
    os.environ["APP_DIR"] = tmp.name
    from cybershorts import lab_captions, lab_edit as E, lab_render as R
    from cybershorts.config import load

    cfg = load()
    work = cfg.path("work")
    work.mkdir(parents=True, exist_ok=True)
    timings: list[tuple[str, float, bool]] = []
    rss = [0]

    def stage(name: str, scales: bool = True):
        class _S:
            def __enter__(s):
                s.t = time.time()

            def __exit__(s, *a):
                timings.append((name, time.time() - s.t, scales))
                rss[0] = max(rss[0], resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
                print("  %-12s %6.1fs  (child peak RSS so far %d MB)" % (name, timings[-1][1], rss[0] // 1024), flush=True)
        return _S()

    src = work / "recording.mp4"
    with stage("synth source", False):
        make_source(src)
    kit = synth_kit(work)
    ok = True

    def check(cond: bool, msg: str) -> None:
        nonlocal ok
        print(("PASS  " if cond else "FAIL  ") + msg)
        ok = ok and cond

    with stage("probe"):
        p = E.probe(src, cfg)
    print("source %dx%d @%.1f fps, %.2fs, audio=%s" % (p.width, p.height, p.fps, p.duration, p.has_audio))
    with stage("audio clean"):
        meas = E.parse_loudnorm(E.run_ff(E.audio_measure_cmd(cfg, src, p), timeout=600, what="measure", stderr=True))
        full = work / "lab_full.wav"
        E.run_ff(E.audio_clean_cmd(cfg, src, p, meas, full), timeout=600, what="clean")
    with stage("silence"):
        sil = E.parse_silences(E.run_ff(E.silence_cmd(cfg, full), timeout=600, what="silence", stderr=True), p.duration)
    with stage("freeze"):
        frz = E.parse_freezes(E.run_ff(E.freeze_cmd(cfg, src), timeout=600, what="freeze", stderr=True), p.duration)
    print("silences %s\nfreezes  %s" % ([(round(a, 2), round(b, 2)) for a, b in sil],
                                        [(round(a, 2), round(b, 2)) for a, b in frz]))
    with stage("plan+cut audio"):
        ranges = E.plan_cuts(cfg, p.duration, sil, frz)
        tm = E.TimeMap(ranges, p.duration)
        cut = work / "lab_cut.wav"
        E.run_ff(E.audio_cut_cmd(cfg, full, ranges, cut), timeout=600, what="audio cut")
    intro_s, outro_s = E.edit_seconds(cfg)
    total = intro_s + tm.duration + outro_s
    print("kept %d ranges, edited %.2fs (removed %.2fs), total %.2fs" % (len(ranges), tm.duration, tm.removed, total))
    with stage("mix"):
        mix = work / "lab_mix.wav"
        E.run_ff(E.mix_cmd(cfg, cut, intro_s, outro_s, mix, theme=kit["theme"], sting=kit["sting"], bed=kit["bed"]),
                 timeout=600, what="mix")
    with stage("cards", False):
        cards = R.render_cards(cfg, work, "lab_1", "Scanning my homelab with nmap and Wireshark")
    final = cfg.path("videos", "lab_smoke.mp4")
    final.parent.mkdir(parents=True, exist_ok=True)
    with stage("final encode"):
        R.render_final(cfg, src, p, ranges, mix, final, cards=cards)
    R.remove_cards(cards)
    with stage("thumbnail", False):
        at = intro_s + tm.old_to_new(20.0)
        thumb = R.render_thumbnail(cfg, final, at, "port scan live demo", work, out_dir / "thumbnail.jpg")
    with stage("srt"):
        segs = []
        for i in range(0, int(tm.duration) - 3, 4):
            ws = [{"start": i + j * 0.4, "end": i + j * 0.4 + 0.35, "word": w} for j, w in
                  enumerate("now we run an nmap scan against the metasploitable box".split())]
            segs.append({"start": i, "end": ws[-1]["end"], "text": " ".join(w["word"] for w in ws), "words": ws})
        cues = lab_captions.build_cues(segs, offset=intro_s)
        srt = lab_captions.format_srt(cues)
        (work / "lab_smoke.srt").write_text(srt, encoding="utf-8")
    with stage("preview"):
        prev = R.render_preview(cfg, final, work / "lab_preview.mp4", total)

    # ---- checks
    v = probe_json(final, "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,duration")
    a = probe_json(final, "stream=duration", "a:0")
    fmt = probe_json(final, "format=duration", "v:0")
    fdur = float(fmt["duration"])
    check((int(v["width"]), int(v["height"])) == (1920, 1080), "size %sx%s" % (v["width"], v["height"]))
    check(v["avg_frame_rate"] == "30/1", "fps %s" % v["avg_frame_rate"])
    check(abs(fdur - total) <= 0.1, "duration %.3f vs intro+edited+outro %.3f" % (fdur, total))
    nb = int(v["nb_frames"])
    check(abs(nb - round(total * 30)) <= 1, "frames %d vs %d" % (nb, round(total * 30)))
    drift = abs(float(v["duration"]) - float(a["duration"]))
    check(drift < 1 / 30, "A/V stream duration drift %.4fs" % drift)
    cut_dur = float(probe_json(cut, "format=duration", "a:0")["duration"])
    check(abs(cut_dur - tm.duration) < 1 / 30 + 1e-3, "cut audio %.3fs vs video edit %.3fs" % (cut_dur, tm.duration))
    ma, mb = MOTION_SILENCE
    check(any(a0 <= ma + 0.4 and b0 >= mb - 0.4 for a0, b0 in ranges), "silence over motion (%g-%gs) was not cut" % (ma, mb))
    check(any(a0 <= 14.0 and b0 >= 15.5 for a0, b0 in ranges) is False, "1.5 s still-picture silence was cut")
    check(tm.removed > 3.0, "silent still stretches removed (%.2fs)" % tm.removed)
    check(thumb is not None and thumb.stat().st_size < 2 * 1024 * 1024, "thumbnail written")
    check(prev.stat().st_size <= 45 * 1024 * 1024 and (probe_json(prev, "stream=width,height")["width"] == "1280"),
          "preview %.1f MB 1280 wide" % (prev.stat().st_size / 1e6))
    check(srt.count("-->") >= 3, "SRT has %d cues" % srt.count("-->"))
    leftovers = list(work.glob("lab_1_*")) + list(final.parent.glob("*.tmp.mp4"))
    check(not leftovers, "no temp files left %s" % leftovers)

    # ---- frames
    cut_new = intro_s + tm.old_to_new(ranges[1][0]) if len(ranges) > 1 else intro_s + 1.0
    still_at(final, 0.15, out_dir / "intro_midfade.png")
    still_at(final, cut_new + 1 / 30, out_dir / "after_cut.png")
    still_at(final, total - outro_s + 6.0 if outro_s > 6 else total - 1, out_dir / "outro_6s.png")
    print("frames in %s: intro_midfade.png after_cut.png outro_6s.png thumbnail.jpg" % out_dir)

    # ---- timings
    wall = sum(t for _, t, _ in timings)
    print("\nper-stage wall time:")
    for n, t, _ in timings:
        print("  %-14s %7.1fs" % (n, t))
    print("total %.1fs; peak child RSS %d MB" % (wall, rss[0] // 1024))
    k = 480.0 / SRC_SECONDS
    est = sum(t * (k if s else 1) for n, t, s in timings if n != "synth source")
    print("8-minute extrapolation (linear in source length, cards/thumbnail fixed): ~%.1f min "
          "(this machine; target box is slower)" % (est / 60))
    tmp.cleanup()
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
