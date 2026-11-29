"""Lab walkthrough rendering: title cards, the single final encode, thumbnail and review preview.

Interface for the orchestrator (lab.py):

    cards = render_cards(cfg, work, prefix, title, channel=None, handle=None) -> dict
        # {"intro_png", "intro_ass", "outro_png", "outro_ass"} under `work` named {prefix}_*; one
        # recap_render.render_background run (intro and outro share the PNG). channel/handle default to
        # channel.name / channel.handle from config.

    render_final(cfg, src, probe, ranges, audio_wav, out, *, cards=None, title="", work=None, prefix=None)
        -> Path
        # `ranges` = kept (start, end) source ranges (lab_edit.plan_cuts); `audio_wav` = the stereo mix from
        # lab_edit.mix_cmd (intro + cut voice + outro). Pass `cards=` from render_cards, or leave it None
        # and give `title`, `work`, `prefix` and the cards are built (and removed again) here. One x264
        # encode (lab_edit.final_cmd/run_final); the .tmp output never survives a failure. The total
        # length is intro + TimeMap(ranges).duration + outro, see final_seconds().

    render_thumbnail(cfg, final, at, text, work, out_jpg) -> Path | None
        # `at` in FINAL-video seconds (lab_meta's thumbnail_at). Never raises; None when even the plain
        # background fallback fails (the review is then sent without a thumbnail).

    render_preview(cfg, src, out, duration) -> Path
        # lab.preview: 1280x720@15fps sized to lab.preview.max_mb; 854x480 when the 720p bitrate would be
        # below lab.preview.min_kbps_720.

Temp files all start with the given prefix / `lab_thumb_`; callers delete `work/lab_{id}_*` in a finally.
"""
from __future__ import annotations

import logging
from pathlib import Path

from . import lab_cards, lab_edit, recap_render
from .config import Config

log = logging.getLogger("cybershorts")

AUDIO_KBPS = 64
PREVIEW_CAP_KBPS = 2500
PREVIEW_480 = (854, 480)
THUMB_BLUR_FROM = 0.45     # the right 55% of the still is blurred and darkened under the text


def _lab(cfg: Config, key: str, default):
    v = cfg.get(f"lab.{key}", default)
    return default if v is None else v


def final_seconds(cfg: Config, ranges: list[tuple[float, float]]) -> float:
    """Total length of the final video: intro + edited main + outro (all on the frame grid)."""
    intro_s, outro_s = lab_edit.edit_seconds(cfg)
    return intro_s + lab_edit.TimeMap(ranges).duration + outro_s


# ---------------------------------------------------------------- cards
def render_cards(cfg: Config, work: Path | str, prefix: str, title: str, *, channel: str | None = None,
                 handle: str | None = None) -> dict:
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    w, h = int(_lab(cfg, "width", 1920)), int(_lab(cfg, "height", 1080))
    intro_s, outro_s = lab_edit.edit_seconds(cfg)
    channel = cfg.get("channel.name", "") if channel is None else channel
    handle = cfg.get("channel.handle", "") if handle is None else handle
    png = recap_render.render_background(cfg, work / f"{prefix}_card.png", w=w, h=h)
    intro_ass = work / f"{prefix}_intro.ass"
    outro_ass = work / f"{prefix}_outro.ass"
    intro_ass.write_text(lab_cards.intro_ass(cfg, title, channel, handle, intro_s), encoding="utf-8")
    outro_ass.write_text(lab_cards.outro_ass(cfg, handle, outro_s, str(cfg.get("channel.sign_off", "") or "")),
                         encoding="utf-8")
    return {"intro_png": png, "intro_ass": intro_ass, "outro_png": png, "outro_ass": outro_ass}


def remove_cards(cards: dict) -> None:
    for p in {Path(v) for v in cards.values()}:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- final encode
def render_final(cfg: Config, src: Path | str, probe: lab_edit.Probe, ranges: list[tuple[float, float]],
                 audio_wav: Path | str, out: Path | str, *, cards: dict | None = None, title: str = "",
                 work: Path | str | None = None, prefix: str | None = None) -> Path:
    if not ranges:
        raise ValueError("nothing to render: empty cut list")
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    own_cards = cards is None
    if own_cards:
        if work is None or not prefix:
            raise ValueError("render_final needs cards=, or title/work/prefix to build them")
        cards = render_cards(cfg, work, prefix, title)
    try:
        total = final_seconds(cfg, ranges)
        argv = lab_edit.final_cmd(
            cfg, Path(src).resolve(), probe, ranges,
            Path(cards["intro_png"]).resolve(), Path(cards["intro_ass"]).resolve(),
            Path(cards["outro_png"]).resolve(), Path(cards["outro_ass"]).resolve(),
            Path(audio_wav).resolve(), total, out)
        return lab_edit.run_final(cfg, argv, out)
    finally:
        if own_cards:
            remove_cards(cards)


# ---------------------------------------------------------------- thumbnail
def thumb_still_cmd(png: Path | str, out: Path | str) -> list[str]:
    """Blur + darken the right 55% of the still so the title text sits on a calm panel."""
    f = (f"[0:v]split[a][b];[b]crop=iw*{1 - THUMB_BLUR_FROM:.2f}:ih:iw*{THUMB_BLUR_FROM:.2f}:0,"
         "boxblur=14:2,eq=brightness=-0.30:saturation=0.8[c];"
         f"[a][c]overlay=x=main_w*{THUMB_BLUR_FROM:.2f}:y=0,format=rgb24[v]")
    return lab_edit._ff("-i", str(png), "-filter_complex", f, "-map", "[v]", "-frames:v", "1", "-update", "1",
                        *lab_edit.THREADS, str(out))


def render_thumbnail(cfg: Config, final: Path | str, at: float, text: str, work: Path | str,
                     out_jpg: Path | str) -> Path | None:
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    still = work / "lab_thumb_still.png"
    blur = work / "lab_thumb_blur.png"
    ass = work / "lab_thumb.ass"
    try:
        try:
            recap_render.extract_still(final, still, w=1280, h=720, at=float(at))
        except Exception as e:  # noqa: BLE001 - fall back to the plain background, a thumbnail beats none
            log.warning("thumbnail still failed (%s); using the plain background", e)
            recap_render.extract_still(None, still, w=1280, h=720)
        lab_edit.run_ff(thumb_still_cmd(still, blur), timeout=120, what="thumbnail blur")
        ass.write_text(lab_cards.thumbnail_ass(cfg, text, w=1280, h=720), encoding="utf-8")
        return recap_render.render_thumbnail(cfg, blur, ass, out_jpg)
    except Exception as e:  # noqa: BLE001
        log.warning("lab thumbnail failed: %s", e)
        return None
    finally:
        for p in (still, blur, ass):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------- preview
def preview_plan(cfg: Config, duration: float) -> tuple[int, int, int]:
    """(width, height, video kbit/s): 720p, or 480p when 720p would drop below lab.preview.min_kbps_720."""
    pv = _lab(cfg, "preview", {}) or {}
    max_mb = float(pv.get("max_mb", 45))
    h = int(pv.get("height", 720))
    w = round(h * 16 / 9 / 2) * 2
    kbps = recap_render.preview_bitrate_kbps(duration, max_mb, AUDIO_KBPS, PREVIEW_CAP_KBPS)
    if kbps < float(pv.get("min_kbps_720", 450)):
        w, h = PREVIEW_480
    return w, h, kbps


def preview_cmd(cfg: Config, src: Path | str, out: Path | str, w: int, h: int, kbps: int) -> list[str]:
    fps = int((_lab(cfg, "preview", {}) or {}).get("fps", 15))
    vf = f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=bicubic"
    return lab_edit._ff("-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k",
                        "-maxrate", f"{int(kbps * 1.3)}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                        "-ac", "1", "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ar", "44100",
                        *lab_edit.THREADS, "-movflags", "+faststart", str(out))


def render_preview(cfg: Config, src: Path | str, out: Path | str, duration: float) -> Path:
    src, out = Path(src).resolve(), Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    max_mb = float((_lab(cfg, "preview", {}) or {}).get("max_mb", 45))
    timeout = int(_lab(cfg, "render_timeout", 5400))
    w, h, kbps = preview_plan(cfg, duration)
    lab_edit.run_ff(preview_cmd(cfg, src, out, w, h, kbps), timeout=timeout, what="ffmpeg preview")
    if out.stat().st_size > max_mb * 1024 * 1024:
        kbps2 = max(recap_render.MIN_PREVIEW_KBPS, int(kbps * 0.7))
        log.warning("Preview %.1f MiB > %.0f MiB; retrying at %dk", out.stat().st_size / 1048576, max_mb, kbps2)
        lab_edit.run_ff(preview_cmd(cfg, src, out, w, h, kbps2), timeout=timeout, what="ffmpeg preview")
    return out
