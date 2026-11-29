"""Lab walkthrough editing: probe, audio clean-up, silence/freeze based cutting, mix and final encode.

Every `*_cmd` function is a pure argv builder (no I/O besides reading config); `run_ff` is the only place
that spawns ffmpeg. The cut list is a list of kept (start, end) ranges in source seconds, snapped to the
frame grid, applied with a single `select` expression on video and an `aselect` on audio chopped into
one-frame (1/fps s) chunks so both streams drop exactly the same frames.
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Config

log = logging.getLogger("cybershorts")

THREADS = ["-threads", "2"]
SR = 48000
FREEZE_DB = -60          # freezedetect noise tolerance (mean frame difference), see freeze_cmd
FREEZE_MIN = 1.0         # shortest still window worth reporting, seconds
FFMPEG_ARG_MAX = 100_000  # one argv string is limited to 128 KiB on Linux
_EPS = 1e-6


def _lab(cfg: Config, key: str, default):
    v = cfg.get(f"lab.{key}", default)
    return default if v is None else v


def _fps(cfg: Config) -> int:
    return max(1, int(_lab(cfg, "fps", 30)))


def _ff(*args: str) -> list[str]:
    return ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]


def _ff_info(*args: str) -> list[str]:
    """Like _ff but keeps the filters' own log lines (silencedetect, freezedetect, loudnorm) in stderr."""
    return ["ffmpeg", "-y", "-hide_banner", "-nostats", "-loglevel", "info", *args]


def run_ff(argv: list[str], *, timeout: int, what: str, cwd: Path | str | None = None,
           stderr: bool = False) -> str:
    """Run ffmpeg/ffprobe. Returns stderr when `stderr` else stdout. Raises RuntimeError on any failure."""
    try:
        r = subprocess.run(argv, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                           timeout=timeout, errors="replace")
    except FileNotFoundError as e:
        raise RuntimeError(f"{argv[0]} not found; install ffmpeg") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{what} timed out after {timeout}s") from e
    if r.returncode != 0:
        raise RuntimeError(f"{what} failed (exit {r.returncode}): {(r.stderr or '').strip()[-1500:]}")
    return (r.stderr if stderr else r.stdout) or ""


def _snap(sec: float, fps: int) -> float:
    return round(float(sec) * fps) / fps


def edit_seconds(cfg: Config) -> tuple[float, float]:
    """(intro, outro) seconds from config, snapped to whole frames so audio and video agree exactly."""
    fps = _fps(cfg)
    return (_snap(max(0.0, float(_lab(cfg, "intro_seconds", 3))), fps),
            _snap(max(0.0, float(_lab(cfg, "outro_seconds", 12))), fps))


# ---------------------------------------------------------------- probe
@dataclass
class Probe:
    duration: float
    width: int
    height: int
    fps: float
    vcodec: str
    has_audio: bool
    a_index: int      # absolute ffprobe stream index of the chosen audio stream (-1 when none)
    a_start: float    # start_time of that audio stream
    v_start: float    # start_time of the video stream


def _num(v, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _rate(s: str | None) -> float:
    try:
        a, _, b = str(s or "").partition("/")
        r = float(a) / float(b) if b else float(a)
    except (ValueError, ZeroDivisionError):
        return 0.0
    return r if math.isfinite(r) else 0.0


def parse_probe(data: dict | str, audio_track: int = 0) -> Probe:
    """Parse `ffprobe -show_format -show_streams -of json`. `audio_track` counts audio streams from 0."""
    if isinstance(data, str):
        data = json.loads(data)
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("no video stream")
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    a = None
    if audios:
        a = audios[audio_track] if 0 <= int(audio_track) < len(audios) else audios[0]
    dur = _num((data.get("format") or {}).get("duration"))
    if dur <= 0:
        dur = _num(video.get("duration"))
    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or 30.0
    return Probe(duration=dur, width=int(video.get("width") or 0), height=int(video.get("height") or 0),
                 fps=fps, vcodec=str(video.get("codec_name") or ""), has_audio=a is not None,
                 a_index=int(a["index"]) if a is not None else -1,
                 a_start=_num(a.get("start_time")) if a is not None else 0.0,
                 v_start=_num(video.get("start_time")))


def probe_cmd(path: Path | str) -> list[str]:
    return ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]


def probe(path: Path | str, cfg: Config | None = None) -> Probe:
    track = int(_lab(cfg, "audio_track", 0)) if cfg is not None else 0
    out = run_ff(probe_cmd(path), timeout=120, what="ffprobe")
    try:
        return parse_probe(out, track)
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"ffprobe could not read {Path(path).name}: {e}") from e


# ---------------------------------------------------------------- audio clean-up
def _loudness(cfg: Config) -> tuple[float, float, float]:
    ln = _lab(cfg, "loudness", {}) or {}
    return (float(ln.get("i", -16)), float(ln.get("tp", -1.5)), float(ln.get("lra", 11)))


def _voice_chain(cfg: Config) -> list[str]:
    """Filters shared by the measuring and the final pass (the measurement must see the same signal)."""
    f = [f"aformat=sample_rates={SR}:channel_layouts=mono"]
    hp = float(_lab(cfg, "highpass_hz", 80) or 0)
    if hp > 0:
        f.append(f"highpass=f={hp:g}")
    if bool(_lab(cfg, "denoise", True)):
        f.append("afftdn=nr=12:nf=-50")
    return f


def _audio_map(p: Probe) -> list[str]:
    return ["-map", f"0:{p.a_index}"] if p.a_index >= 0 else ["-map", "0:a:0"]


def audio_measure_cmd(cfg: Config, src: Path | str, p: Probe) -> list[str]:
    """First loudnorm pass: prints a JSON block to stderr (parse with parse_loudnorm)."""
    i, tp, lra = _loudness(cfg)
    af = ",".join([*_voice_chain(cfg), f"loudnorm=I={i:g}:TP={tp:g}:LRA={lra:g}:print_format=json"])
    return _ff_info("-i", str(src), *_audio_map(p), "-vn", "-sn", "-af", af, "-f", "null", "-")


_LN_KEYS = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
_LN_RANGE = {"input_i": (-99.0, 0.0), "input_tp": (-99.0, 99.0), "input_lra": (0.0, 99.0),
             "input_thresh": (-99.0, 0.0), "target_offset": (-99.0, 99.0)}


def parse_loudnorm(stderr: str) -> dict:
    """The last loudnorm JSON block in ffmpeg's stderr -> floats (silence's -inf clamps to loudnorm's range)."""
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr or "", re.S)
    if not blocks:
        raise ValueError("no loudnorm measurement in ffmpeg output")
    try:
        raw = json.loads(blocks[-1])
    except json.JSONDecodeError as e:
        raise ValueError(f"unreadable loudnorm measurement: {e}") from e
    out: dict = {}
    for k in _LN_KEYS:
        if k not in raw:
            raise ValueError(f"loudnorm measurement lacks {k}")
        s = str(raw[k]).strip().lower()
        v = -99.0 if s in ("-inf", "-infinity") else 99.0 if s in ("inf", "+inf", "infinity") else _num(s, math.nan)
        if math.isnan(v):
            raise ValueError(f"loudnorm measurement has a bad {k}: {raw[k]!r}")
        lo, hi = _LN_RANGE[k]
        out[k] = min(max(v, lo), hi)
    return out


def audio_clean_cmd(cfg: Config, src: Path | str, p: Probe, measured: dict | None, out_wav: Path | str) -> list[str]:
    """48 kHz mono wav on the video's own clock: offset-corrected, filtered, loudnorm (linear, second pass),
    padded/trimmed to exactly the video duration."""
    i, tp, lra = _loudness(cfg)
    chain = ["asetpts=PTS-STARTPTS"]  # drop the stream's own start offset; it is re-applied explicitly below
    d = p.a_start - p.v_start
    if d > 0.002:
        chain.append(f"adelay={int(round(d * 1000))}:all=1")
    elif d < -0.002:
        chain.append(f"atrim=start={-d:.3f},asetpts=PTS-STARTPTS")
    # fill timestamp gaps (mic dropouts) with silence so later audio does not play early
    chain.append(f"aresample={SR}:async=1:first_pts=0")
    chain += _voice_chain(cfg)
    ln = f"loudnorm=I={i:g}:TP={tp:g}:LRA={lra:g}"
    if measured:
        ln += (f":measured_I={measured['input_i']:g}:measured_TP={measured['input_tp']:g}"
               f":measured_LRA={measured['input_lra']:g}:measured_thresh={measured['input_thresh']:g}"
               f":offset={measured['target_offset']:g}:linear=true")
    chain += [ln, f"aresample={SR}", f"apad=whole_dur={p.duration:.3f}"]
    return _ff("-i", str(src), *_audio_map(p), "-vn", "-sn", "-af", ",".join(chain), "-t", f"{p.duration:.3f}",
               "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", *THREADS, str(out_wav))


# ---------------------------------------------------------------- silence / freeze detection
def silence_cmd(cfg: Config, wav: Path | str) -> list[str]:
    noise = float(_lab(cfg, "silence_db", -40))
    dmin = max(0.1, float(_lab(cfg, "max_silence", 1.2)))
    return _ff_info("-i", str(wav), "-vn", "-af", f"silencedetect=noise={noise:g}dB:d={dmin:g}", "-f", "null", "-")


_SIL_START = re.compile(r"silence_start:\s*(-?[0-9.]+(?:e[-+]?\d+)?)")
_SIL_END = re.compile(r"silence_end:\s*(-?[0-9.]+(?:e[-+]?\d+)?)")
_FRZ_START = re.compile(r"freeze_start:\s*(-?[0-9.]+(?:e[-+]?\d+)?)")
_FRZ_END = re.compile(r"freeze_end:\s*(-?[0-9.]+(?:e[-+]?\d+)?)")


def _pairs(stderr: str, start_re: re.Pattern, end_re: re.Pattern, dur: float) -> list[tuple[float, float]]:
    """Pair start/end markers in order; a start without an end runs to EOF (`dur`)."""
    out: list[tuple[float, float]] = []
    open_start: float | None = None
    for line in (stderr or "").splitlines():
        m = start_re.search(line)
        if m:
            if open_start is not None:
                out.append((open_start, dur))
            open_start = max(0.0, float(m.group(1)))
            continue
        m = end_re.search(line)
        if m and open_start is not None:
            out.append((open_start, min(float(m.group(1)), dur)))
            open_start = None
    if open_start is not None:
        out.append((open_start, dur))
    return [(a, b) for a, b in out if b > a]


def parse_silences(stderr: str, dur: float) -> list[tuple[float, float]]:
    return _pairs(stderr, _SIL_START, _SIL_END, dur)


def freeze_cmd(cfg: Config, src: Path | str) -> list[str]:
    """Still-window detection on a cheap 5 fps, 640 px copy of the video (cursor blinks stay 'still')."""
    vf = ("setpts=PTS-STARTPTS,scale=640:-2:flags=fast_bilinear,fps=5,"
          f"freezedetect=n={FREEZE_DB}dB:d={FREEZE_MIN:g}")
    return _ff_info("-i", str(src), "-map", "0:v:0", "-an", "-sn", "-vf", vf, "-f", "null", "-")


def parse_freezes(stderr: str, dur: float) -> list[tuple[float, float]]:
    return _pairs(stderr, _FRZ_START, _FRZ_END, dur)


# ---------------------------------------------------------------- cut list
def _intersect(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    a, b = sorted(a), sorted(b)
    out: list[tuple[float, float]] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi > lo:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def cut_ranges(silences: list[tuple[float, float]], dur: float, *, max_silence: float, keep: float, fps: int,
               freezes: list[tuple[float, float]] | None = None) -> list[tuple[float, float]]:
    """Kept (start, end) ranges in source seconds, on the 1/fps grid.

    A silence (or, with `freezes`, its overlap with a still-picture window; `freezes=[]` means nothing is
    still, so nothing is cut) longer than `max_silence` loses everything except `keep` seconds on each
    side. Leading and trailing silences keep `keep` only next to the speech. Cuts only ever shrink
    (frame-snapped inwards), so speech is never clipped. The source duration is floored to whole frames.
    """
    fps = max(1, int(fps))
    nframes = int(math.floor(float(dur) * fps + _EPS))
    if nframes <= 0:
        return []
    end_t = nframes / fps
    sil = [(max(0.0, a), min(b, float(dur))) for a, b in silences if b > a]
    if freezes is not None:
        sil = _intersect(sil, [(max(0.0, a), min(b, float(dur))) for a, b in freezes if b > a])
    joined: list[list[float]] = []
    for a, b in sorted(sil):  # touching silences (or freeze/silence pieces) are one stretch
        if joined and a <= joined[-1][1] + 1e-3:
            joined[-1][1] = max(joined[-1][1], b)
        else:
            joined.append([a, b])
    removals: list[tuple[int, int]] = []
    for a, b in joined:
        if b - a <= max_silence + _EPS:
            continue
        lead = a <= _EPS
        trail = b >= float(dur) - 0.02
        ra = a if lead else a + keep
        rb = b if trail else b - keep
        fa = math.ceil(ra * fps - _EPS)
        fb = nframes if trail else math.floor(rb * fps + _EPS)
        fa, fb = max(0, fa), min(nframes, fb)
        if fb > fa:
            removals.append((fa, fb))
    merged: list[list[int]] = []
    for fa, fb in sorted(removals):
        if merged and fa <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], fb)
        else:
            merged.append([fa, fb])
    kept: list[tuple[float, float]] = []
    pos = 0
    for fa, fb in merged:
        if fa > pos:
            kept.append((pos / fps, fa / fps))
        pos = fb
    if pos < nframes:
        kept.append((pos / fps, end_t))
    return kept


def plan_cuts(cfg: Config, dur: float, silences: list[tuple[float, float]],
              freezes: list[tuple[float, float]] | None) -> list[tuple[float, float]]:
    """Apply the lab.trim_silence / lab.static_only switches. Off = the whole (frame-floored) clip."""
    fps = _fps(cfg)
    if not bool(_lab(cfg, "trim_silence", True)):
        return cut_ranges([], dur, max_silence=1.0, keep=0.0, fps=fps)
    return cut_ranges(silences, dur, max_silence=float(_lab(cfg, "max_silence", 1.2)),
                      keep=float(_lab(cfg, "keep_silence", 0.35)), fps=fps,
                      freezes=(freezes or []) if bool(_lab(cfg, "static_only", True)) else None)


class TimeMap:
    """Old <-> new timeline mapping for a list of kept (start, end) ranges."""

    def __init__(self, ranges: list[tuple[float, float]], source_duration: float | None = None):
        self.ranges = [(float(a), float(b)) for a, b in ranges if b > a]
        self._cum: list[float] = []
        acc = 0.0
        for a, b in self.ranges:
            self._cum.append(acc)
            acc += b - a
        self.duration = acc
        self.source_duration = source_duration
        self._starts = [a for a, _b in self.ranges]
        self._news = list(self._cum)

    @property
    def removed(self) -> float:
        """Seconds cut from the source (needs source_duration for a trailing cut; else inner gaps and the head)."""
        if self.source_duration is not None:
            return max(0.0, float(self.source_duration) - self.duration)
        if not self.ranges:
            return 0.0
        return max(0.0, self.ranges[-1][1] - self.duration)

    def old_to_new(self, t: float) -> float:
        """Source time -> edited time; a time inside a cut maps to the cut point."""
        if not self.ranges:
            return 0.0
        i = bisect.bisect_right(self._starts, t) - 1
        if i < 0:
            return 0.0
        a, b = self.ranges[i]
        if t < b:
            return self._cum[i] + (t - a)
        return self._cum[i] + (b - a)

    def new_to_old(self, t: float) -> float:
        """Edited time -> source time (clamped to the edited duration)."""
        if not self.ranges:
            return 0.0
        t = min(max(t, 0.0), self.duration)
        i = bisect.bisect_right(self._news, t) - 1
        i = max(0, min(i, len(self.ranges) - 1))
        a, b = self.ranges[i]
        return min(a + (t - self._cum[i]), b)


# ---------------------------------------------------------------- select expressions
def select_expr(ranges: list[tuple[float, float]]) -> str:
    """`gte(t,A)*lt(t,B)+...`. Bounds sit 1 ms before the frame grid so frames exactly on a boundary behave."""
    if not ranges:
        raise ValueError("no ranges to keep")
    return "+".join(f"gte(t,{max(a - 0.001, 0):.4f})*lt(t,{b - 0.001:.4f})" for a, b in ranges)


def _check_len(expr: str) -> None:
    if len(expr) > FFMPEG_ARG_MAX:
        raise ValueError(f"cut list too long for one ffmpeg argument ({len(expr)} chars)")


def audio_cut_cmd(cfg: Config, wav: Path | str, ranges: list[tuple[float, float]], out_wav: Path | str) -> list[str]:
    """Drop the same frames from the clean wav: 1/fps-long audio frames, aselect, regenerated timestamps."""
    fps = _fps(cfg)
    expr = select_expr(ranges)
    _check_len(expr)
    n = SR // fps
    af = f"asetnsamples=n={n}:p=1,aselect='{expr}',asetpts=N/{SR}/TB"
    return _ff("-i", str(wav), "-af", af, "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", *THREADS, str(out_wav))


# ---------------------------------------------------------------- audio mix (intro / outro)
def kit_audio(cfg: Config) -> dict:
    """{'theme','sting','bed'} -> Path|None from the sound kit (all None when sound/music are disabled)."""
    from . import music, sound
    out: dict = {"theme": None, "sting": None, "bed": None}
    if not sound.enabled(cfg):
        return out
    out["theme"] = sound.kit_file(cfg, "theme")
    out["sting"] = sound.kit_file(cfg, "outro")
    if cfg.get("music.enabled", True):
        for b in music.kit_beds(cfg):
            try:
                if b.stat().st_size > 0:
                    out["bed"] = b
                    break
            except OSError:
                continue
    return out


def mix_cmd(cfg: Config, main_wav: Path | str, intro_s: float, outro_s: float, out_wav: Path | str, *,
            theme: Path | str | None = None, sting: Path | str | None = None,
            bed: Path | str | None = None) -> list[str]:
    """intro (theme or silence) + main voice + outro (sting over a bed, or silence) -> stereo 48 kHz wav."""
    from . import sound
    fps = _fps(cfg)
    intro_s, outro_s = _snap(intro_s, fps), _snap(outro_s, fps)
    rc = cfg.get("sound.recap", {}) or {}
    theme_db = float(rc.get("theme_db", sound.DEFAULT_RECAP["theme_db"]))
    bed_db = float(rc.get("bed_db", sound.DEFAULT_RECAP["bed_db"])) + 8.0
    sting_db = sound._gain(cfg, "outro")
    limit = float(cfg.get("sound.limit", sound.DEFAULT_LIMIT))
    st = f"aformat=sample_rates={SR}:channel_layouts=stereo"
    inputs: list[str] = ["-i", str(main_wav)]
    graph: list[str] = [f"[0:a]{st}[main]"]
    n = 1
    labels: list[str] = []

    def silence(secs: float, label: str) -> None:
        nonlocal n
        inputs.extend(["-f", "lavfi", "-t", f"{secs:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"])
        graph.append(f"[{n}:a]atrim=0:{secs:.3f},asetpts=PTS-STARTPTS[{label}]")
        n += 1

    if intro_s > 0:
        if theme:
            inputs += ["-i", str(theme)]
            fade = min(1.0, intro_s)
            graph.append(f"[{n}:a]{st},volume={theme_db:g}dB,atrim=0:{intro_s:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=out:st={max(intro_s - fade, 0):.3f}:d={fade:.3f},"
                         f"apad=whole_dur={intro_s:.3f},atrim=0:{intro_s:.3f}[intro]")
            n += 1
        else:
            silence(intro_s, "intro")
        labels.append("intro")
    labels.append("main")
    if outro_s > 0:
        parts: list[str] = []
        fade = min(1.5, outro_s / 4)
        if sting:
            inputs += ["-i", str(sting)]
            graph.append(f"[{n}:a]{st},volume={sting_db:g}dB,atrim=0:{outro_s:.3f},asetpts=PTS-STARTPTS[stg]")
            parts.append("stg")
            n += 1
        if bed:
            inputs += ["-stream_loop", "-1", "-i", str(bed)]
            graph.append(f"[{n}:a]{st},volume={bed_db:g}dB,atrim=0:{outro_s:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=in:d={fade:.2f}[bd]")
            parts.append("bd")
            n += 1
        if parts:
            mixed = "".join(f"[{x}]" for x in parts) + (
                f"amix=inputs={len(parts)}:duration=longest:normalize=0:dropout_transition=0,"
                f"afade=t=out:st={max(outro_s - fade, 0):.3f}:d={fade:.2f},"
                f"apad=whole_dur={outro_s:.3f},atrim=0:{outro_s:.3f}[outro]")
            graph.append(mixed)
        else:
            silence(outro_s, "outro")
        labels.append("outro")
    cat = "".join(f"[{x}]" for x in labels)
    graph.append(f"{cat}concat=n={len(labels)}:v=0:a=1,alimiter=limit={limit:g}:level=disabled[a]")
    return _ff(*inputs, "-filter_complex", ";".join(graph), "-map", "[a]", "-ar", str(SR), "-ac", "2",
               "-c:a", "pcm_s16le", *THREADS, str(out_wav))


# ---------------------------------------------------------------- final encode
def _esc_filter_path(path: Path | str) -> str:
    """Escape a path for an ffmpeg filter option (two levels: option value, then filtergraph)."""
    s = str(path).replace("\\", "\\\\").replace(":", "\\:")
    return re.sub(r"([\\'\[\],;])", r"\\\1", s)


def tmp_output(out: Path | str) -> Path:
    out = Path(out)
    return out.with_name(out.stem + ".tmp" + out.suffix)


def final_cmd(cfg: Config, src: Path | str, p: Probe, ranges: list[tuple[float, float]],
              intro_png: Path | str, intro_ass: Path | str, outro_png: Path | str, outro_ass: Path | str,
              audio_wav: Path | str, total: float, out: Path | str) -> list[str]:
    """One x264 encode of intro + cut main + outro. Writes tmp_output(out); finish with run_final()."""
    w, h, fps = int(_lab(cfg, "width", 1920)), int(_lab(cfg, "height", 1080)), _fps(cfg)
    intro_s, outro_s = edit_seconds(cfg)
    n_in, n_out = int(round(intro_s * fps)), int(round(outro_s * fps))
    expr = select_expr(ranges)
    _check_len(expr)
    n_last = int(round(max(b for _a, b in ranges) * fps))   # frames up to the end of the last kept range

    def card(label: str, n: int, ass: Path | str, tag: str) -> str:
        return (f"[{label}]scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p,loop=loop=-1:size=1:start=0,"
                f"trim=end_frame={n},setpts=N/{fps}/TB,ass=filename={_esc_filter_path(ass)}[{tag}]")

    graph = [
        card("0:v", n_in, intro_ass, "intro"),
        # tpad: audio that outlasts the video (late-start audio) must not shorten the picture. The cloned
        # tail is endless, so trim closes it at the last kept frame, before select (after select nothing
        # would ever reach trim again and ffmpeg would never finish)
        (f"[1:v:0]setpts=PTS-STARTPTS,fps={fps},tpad=stop_mode=clone:stop=-1,trim=end_frame={n_last},"
         f"select='{expr}',setpts=N/{fps}/TB,"
         f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
         f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p[main]"),
        card("2:v", n_out, outro_ass, "outro"),
        "[intro][main][outro]concat=n=3:v=1:a=0[v]",
    ]
    return _ff("-framerate", str(fps), "-i", str(intro_png), "-i", str(src),
               "-framerate", str(fps), "-i", str(outro_png), "-i", str(audio_wav),
               "-filter_complex_threads", "2", "-filter_complex", ";".join(graph),
               "-map", "[v]", "-map", "3:a:0", "-t", f"{float(total):.3f}",
               "-c:v", "libx264", "-preset", str(_lab(cfg, "preset", "veryfast")), "-crf", str(_lab(cfg, "crf", 20)),
               "-g", str(2 * fps), "-bf", "2", "-pix_fmt", "yuv420p", "-r", str(fps),
               "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
               *THREADS, "-movflags", "+faststart", "-f", "mp4", str(tmp_output(out)))


def run_final(cfg: Config, argv: list[str], out: Path | str, *, cwd: Path | str | None = None) -> Path:
    """Run a final_cmd argv, then move the temp file over `out`; the temp file never survives a failure."""
    out = Path(out)
    tmp = tmp_output(out)
    try:
        run_ff(argv, timeout=int(_lab(cfg, "render_timeout", 5400)), what="ffmpeg final render", cwd=cwd)
        os.replace(tmp, out)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return out
