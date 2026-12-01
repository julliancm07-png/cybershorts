"""FFmpeg composition."""
from __future__ import annotations

import logging
import math
import subprocess
from pathlib import Path

from .config import Config

log = logging.getLogger("cybershorts")

PAD_SECONDS = 0.6


def probe_duration(path: Path | str) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=60,
        )
    except FileNotFoundError as e:
        raise RuntimeError("ffprobe not found; install ffmpeg") from e
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"ffprobe failed for {path}: {r.stderr.strip()[-500:]}")
    return float(r.stdout.strip())


def _segments(beats: list[float] | None, n_clips: int, total: float) -> list[float]:
    """Segment durations summing to `total`: from beat starts if valid, else equal splits."""
    n_clips = max(1, n_clips)
    if beats and len(beats) >= 1:
        starts = [0.0] + [float(b) for b in beats[1:]]
        ok = all(b2 > b1 for b1, b2 in zip(starts, starts[1:])) and starts[-1] < total - 0.05
        if ok:
            ends = starts[1:] + [total]
            return [e - s for s, e in zip(starts, ends)]
    return [total / n_clips] * n_clips


MIN_CUT_EDGE = 0.4


def _split_points(seg_start: float, seg: float, cuts: list[float]) -> list[float]:
    """Segment-relative cut times: inside the segment, >= MIN_CUT_EDGE from both edges and each other."""
    pts: list[float] = []
    for c in sorted(float(x) for x in cuts):
        r = c - seg_start
        if r < MIN_CUT_EDGE or r > seg - MIN_CUT_EDGE:
            continue
        if pts and r - pts[-1] < MIN_CUT_EDGE:
            continue
        pts.append(r)
    return pts


def _cut_graph(segs, clips, cuts, punch_scale, w, h, fps, darken, ken_burns):
    """Filter chains for cut mode: per segment split into sub-parts with alternating zoom/pan."""
    graph: list[str] = []
    labels: list[str] = []
    inputs: list[str] = []
    seg_start = 0.0
    g = 0
    for i, seg in enumerate(segs):
        clip = clips[i % len(clips)]
        inputs += ["-stream_loop", "-1", "-t", f"{seg + 0.5:.3f}", "-i", str(clip)]
        pts = _split_points(seg_start, seg, cuts)
        bounds = [0.0] + pts + [seg]
        k = len(bounds) - 1
        if k > 1:
            graph.append(f"[{i}:v]fps={fps},split={k}" + "".join(f"[s{i}_{j}]" for j in range(k)))
        for j in range(k):
            a, b = bounds[j], bounds[j + 1]
            pd = seg - a if j == k - 1 else b - a
            if k > 1:
                src = (f"[s{i}_{j}]trim=start={a:.3f}" + (f":end={b:.3f}" if j < k - 1 else "")
                       + ",setpts=PTS-STARTPTS,")
            else:
                src = f"[{i}:v]"
            base = 1.12 if ken_burns else 1.0
            fac = base * (punch_scale if g % 2 else 1.0)
            bw, bh = int(round(w * fac / 2) * 2), int(round(h * fac / 2) * 2)
            span = bw - w
            if span > 0:
                travel = min(span, 0.12 * w)
                sign = 1 if g % 2 == 0 else -1
                x = f"min(max({span / 2:.2f}+{sign * travel:.2f}*(t/{pd:.3f}-0.5),0),{span})"
                geo = (f"scale={bw}:{bh}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                       f"crop={w}:{h}:x='{x}':y='(ih-oh)/2'")
            else:
                geo = (f"scale={w}:{h}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                       f"crop={w}:{h}")
            graph.append(
                f"{src}{geo},setsar=1,fps={fps},tpad=stop_mode=clone:stop_duration={pd:.3f},"
                f"trim=duration={pd:.3f},setpts=PTS-STARTPTS,"
                f"eq=brightness={-darken * 0.6:.3f}:saturation=0.7[c{i}_{j}]"
            )
            labels.append(f"[c{i}_{j}]")
            g += 1
        seg_start += seg
    return graph, labels, inputs


MAX_BLUR_WINDOWS = 6
BLUR_FLOOR = 0.3


def _norm_windows(windows, total: float) -> list[tuple[float, float]]:
    """Clamp to [0, total], drop empties, merge overlaps, cap at MAX_BLUR_WINDOWS."""
    spans = []
    for win in windows or []:
        s, e = float(win[0]), float(win[1])
        s, e = max(0.0, s), min(total, e)
        if e - s >= 0.05:
            spans.append((s, e))
    spans.sort()
    merged: list[list[float]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged][:MAX_BLUR_WINDOWS]


def _bounded(cfg: Config, key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(cfg.get(key, default))
    except (TypeError, ValueError):
        return default
    if v != v or v in (float("inf"), float("-inf")):
        return default
    return min(hi, max(lo, v))


def _blur_filter(windows: list[tuple[float, float]], sigma: float, ramp: float, fps: int) -> str:
    """`sendcmd` sigma ramps + timeline-enabled `gblur@sb`; the ';' between commands sits inside
    the single-quoted c='...', so it does not clash with the filtergraph ';' separator."""
    cmds: dict[str, tuple[float, float]] = {}

    def add(t: float, sg: float) -> None:
        cmds[f"{t:.3f}"] = (t, max(BLUR_FLOOR, sg))

    for s, e in windows:
        r = max(0.0, min(ramp, (e - s) / 2))
        n = max(1, math.ceil(r * fps))
        if r <= 0:
            add(s, sigma)
            add(e, BLUR_FLOOR)
            continue
        for k in range(n + 1):  # ramps span exactly [s, s+r] and [e-r, e]
            add(s + k * r / n, sigma * (k / n) ** 0.5)
        for k in range(n + 1):
            add(e - r + k * r / n, sigma * (1 - (k / n) ** 2))
    ordered = sorted(cmds.values())
    # gblur reads sigmaV only at init, so both axes are sent for every step (',' joins same-time commands)
    cmd_s = ";".join(f"{t:.3f} gblur@sb sigma {sg:.2f},gblur@sb sigmaV {sg:.2f}" for t, sg in ordered)
    en = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in windows)
    return f"sendcmd=c='{cmd_s}',gblur@sb=sigma={BLUR_FLOOR}:steps=1:enable='{en}'"


def _watermark_path(cfg: Config) -> Path | None:
    wm = cfg.get("branding.watermark", "brand/logo.png")
    if not wm:
        return None
    p = Path(str(wm)).expanduser()
    if not p.is_absolute():
        p = cfg.path(str(wm))
    return p.resolve() if p.is_file() else None


def _logo_ok(path: Path) -> bool:
    """Quick sanity check (ffprobe, 10 s cap) so a corrupt logo can never stall ffmpeg."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False
    parts = r.stdout.strip().split(",")
    return r.returncode == 0 and len(parts) >= 2 and all(p.strip().isdigit() and int(p) > 0 for p in parts[:2])


def render(cfg: Config, audio_wav: Path | str, ass_path: Path | str,
           broll: Path | str | list[Path | str] | None, out_mp4: Path | str, *,
           beats: list[float] | None = None, watermark: bool = True,
           cuts: list[float] | None = None, punch_scale: float = 1.0,
           blur_windows: list[tuple[float, float]] | None = None) -> Path:
    w = int(cfg.get("video.width", 1080))
    h = int(cfg.get("video.height", 1920))
    fps = int(cfg.get("video.fps", 30))
    crf = str(cfg.get("video.crf", 23))
    preset = str(cfg.get("video.preset", "veryfast"))
    darken = float(cfg.get("video.darken", 0.35))
    ken_burns = bool(cfg.get("broll.ken_burns", True))

    audio = Path(audio_wav).resolve()
    ass = Path(ass_path).resolve()
    out = Path(out_mp4).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(audio)
    total = duration + PAD_SECONDS

    if broll is None or broll == "":
        raw_clips: list = []
    elif isinstance(broll, (list, tuple)):
        raw_clips = list(broll)
    else:
        raw_clips = [broll]
    clips = [Path(c).resolve() for c in raw_clips if c and Path(c).exists()]

    inputs: list[str] = []
    graph: list[str] = []
    n_inputs = 0
    base = "bg"
    if clips:
        segs = _segments(beats, len(clips), total)
        labels = []
        if cuts:
            graph_v2, labels, inputs = _cut_graph(segs, clips, cuts, punch_scale, w, h, fps, darken, ken_burns)
            graph += graph_v2
        for i, seg in enumerate(segs if not cuts else []):
            clip = clips[i % len(clips)]
            inputs += ["-stream_loop", "-1", "-t", f"{seg + 0.5:.3f}", "-i", str(clip)]
            if ken_burns:
                bw, bh = int(round(w * 1.12 / 2) * 2), int(round(h * 1.12 / 2) * 2)
                span = bw - w  # = iw-ow after the scale
                travel = min(span, 0.12 * w)
                sign = 1 if i % 2 == 0 else -1
                x = (f"min(max({span / 2:.2f}+{sign * travel:.2f}*(t/{seg:.3f}-0.5),0),{span})")
                geo = (f"scale={bw}:{bh}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                       f"crop={w}:{h}:x='{x}':y='(ih-oh)/2'")
            else:
                geo = (f"scale={w}:{h}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                       f"crop={w}:{h}")
            graph.append(
                f"[{i}:v]{geo},setsar=1,fps={fps},tpad=stop_mode=clone:stop_duration={seg:.3f},trim=duration={seg:.3f},setpts=PTS-STARTPTS,"
                f"eq=brightness={-darken * 0.6:.3f}:saturation=0.7[c{i}]"
            )
            labels.append(f"[c{i}]")
        graph.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[bg]")
        n_inputs = len(segs)
        bw_list = _norm_windows(blur_windows, total)
        if bw_list:
            graph.append("[bg]" + _blur_filter(
                bw_list, _bounded(cfg, "shorts_v2.blur_sigma", 14.0, 1.0, 40.0),
                _bounded(cfg, "shorts_v2.blur_ramp_s", 0.35, 0.1, 1.0), fps) + "[bgb]")
            base = "bgb"
    else:
        inputs += ["-f", "lavfi", "-i", f"color=c=0x0b1020:s={w}x{h}:r={fps}"]
        graph.append("[0:v]setsar=1[bg]")
        n_inputs = 1

    wm = _watermark_path(cfg) if watermark else None
    if wm and not _logo_ok(wm):
        log.warning("Watermark %s is not a valid image; rendering without it", wm)
        wm = None
    last = base
    if wm:
        size = int(cfg.get("branding.watermark_size", 150))
        opacity = float(cfg.get("branding.watermark_opacity", 0.85))
        inputs += ["-i", str(wm)]
        graph.append(f"[{n_inputs}:v]scale={size}:-1,format=rgba,colorchannelmixer=aa={opacity:.2f}[wm]")
        graph.append(f"[{base}][wm]overlay=x=W-w-36:y=36[ov]")
        last = "ov"
        n_inputs += 1
    graph.append(f"[{last}]format=yuv420p,ass={ass.name}[v]")
    graph.append(f"[{n_inputs}:a]apad=pad_dur={PAD_SECONDS}[a]")

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        *inputs, "-i", str(audio),
        "-filter_complex", ";".join(graph),
        "-map", "[v]", "-map", "[a]",
        "-t", f"{total:.3f}",
        "-c:v", "libx264", "-preset", preset, "-crf", crf, "-maxrate", "6M", "-bufsize", "12M", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
        "-movflags", "+faststart", str(out),
    ]
    try:
        r = subprocess.run(cmd, cwd=str(ass.parent), capture_output=True, text=True, timeout=900)
    except FileNotFoundError as e:
        raise RuntimeError("ffmpeg not found; install ffmpeg") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("ffmpeg timed out after 900s") from e
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed (exit {r.returncode}): {r.stderr.strip()[-1500:]}")
    return out
