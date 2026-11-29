"""Lab walkthrough captions: whisper transcription (own model cache) and SRT cue building.

Segments are dicts {"start", "end", "text", "words": [{"start", "end", "word"}]} on the timeline of the
audio that was transcribed (the cut audio, i.e. the edited main video). Pure helpers import without
faster-whisper.
"""
from __future__ import annotations

import logging
from pathlib import Path

from .config import Config

log = logging.getLogger("cybershorts")

SENTENCE_END = (".", "!", "?")
CLAUSE_END = (",", ";", ":")
WORD_GAP = 0.9        # a pause this long between two words ends the cue
PROMPT_CHARS = 800

_MODEL_CACHE: dict = {}


def _lab(cfg: Config, key: str, default):
    v = cfg.get(f"lab.{key}", default)
    return default if v is None else v


def model_name(cfg: Config) -> str:
    return str(_lab(cfg, "whisper_model", "") or cfg.get("captions.whisper_model", "base.en") or "base.en")


def _model(cfg: Config):
    from faster_whisper import WhisperModel  # lazy; heavy import

    name = model_name(cfg)
    if name not in _MODEL_CACHE:
        _MODEL_CACHE[name] = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=2,
                                          download_root=str(cfg.path("models")))
    return _MODEL_CACHE[name]


def transcribe(cfg: Config, wav: Path | str) -> list[dict]:
    """Word-timed transcript of `wav` -> [{start, end, text, words}], no empty or likely-hallucinated segments."""
    model = _model(cfg)
    prompt = str(_lab(cfg, "whisper_prompt", "") or "")[:PROMPT_CHARS] or None
    lang = str(_lab(cfg, "language", "") or "") or None
    segments, _info = model.transcribe(str(wav), word_timestamps=True, vad_filter=True,
                                       initial_prompt=prompt, language=lang,
                                       condition_on_previous_text=False)
    out: list[dict] = []
    for seg in segments:
        text = (getattr(seg, "text", "") or "").strip()
        if not text:
            continue
        if float(getattr(seg, "no_speech_prob", 0.0) or 0.0) > 0.8 and float(getattr(seg, "avg_logprob", 0.0) or 0.0) < -1.0:
            continue
        words = []
        for w in getattr(seg, "words", None) or []:
            t = (w.word or "").strip()
            if t:
                words.append({"start": float(w.start), "end": float(w.end), "word": t})
        out.append({"start": float(seg.start), "end": float(seg.end), "text": text, "words": words})
    return out


# ---------------------------------------------------------------- formatting helpers
def srt_time(t: float) -> str:
    """HH:MM:SS,mmm (rounded to the millisecond, never negative)."""
    ms = max(0, int(round(float(t) * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _split_long(word: str, width: int) -> list[str]:
    return [word[i:i + width] for i in range(0, len(word), width)] or [""]


def _greedy(words: list[str], width: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for w in words:
        for piece in (_split_long(w, width) if len(w) > width else [w]):
            if not cur:
                cur = piece
            elif len(cur) + 1 + len(piece) <= width:
                cur += " " + piece
            else:
                lines.append(cur)
                cur = piece
    if cur:
        lines.append(cur)
    return lines


def wrap_lines(text: str, max_chars: int = 42, max_lines: int = 2) -> list[str]:
    """Wrap to at most `max_chars` per line, balancing two lines. May return more than `max_lines` lines when
    the text does not fit (callers use that to decide where a cue ends)."""
    words = text.split()
    if not words:
        return []
    one = " ".join(words)
    if len(one) <= max_chars:
        return [one]
    lines = _greedy(words, max_chars)
    if len(lines) == 2 and all(len(w) <= max_chars for w in words):
        best = lines
        best_w = max(len(x) for x in lines)
        for i in range(1, len(words)):
            a, b = " ".join(words[:i]), " ".join(words[i:])
            if len(a) <= max_chars and len(b) <= max_chars and max(len(a), len(b)) < best_w:
                best, best_w = [a, b], max(len(a), len(b))
        lines = best
    return lines


def format_srt(cues: list[tuple[float, float, str]]) -> str:
    out: list[str] = []
    n = 0
    for start, end, text in cues:
        text = "\n".join(x for x in str(text).splitlines() if x.strip())
        if not text:
            continue
        n += 1
        out.append(f"{n}\n{srt_time(start)} --> {srt_time(max(end, start))}\n{text}\n")
    return "\n".join(out)


# ---------------------------------------------------------------- cues
def _words_of(seg: dict) -> list[tuple[float, float, str]]:
    ws = []
    for w in seg.get("words") or []:
        if isinstance(w, dict):
            ws.append((float(w["start"]), float(w["end"]), str(w["word"]).strip()))
        else:
            ws.append((float(w[0]), float(w[1]), str(w[2]).strip()))
    ws = [w for w in ws if w[2]]
    if ws:
        return ws
    toks = str(seg.get("text", "")).split()  # no word timing: spread evenly over the segment
    if not toks:
        return []
    a, b = float(seg["start"]), float(seg["end"])
    step = max(b - a, 0.0) / len(toks)
    return [(a + i * step, a + (i + 1) * step, t) for i, t in enumerate(toks)]


def _fits(text: str, max_chars: int, max_lines: int) -> bool:
    return len(wrap_lines(text, max_chars, max_lines)) <= max_lines


def build_cues(segments: list[dict], *, max_chars: int = 42, max_lines: int = 2, max_dur: float = 7.0,
               min_dur: float = 0.8, offset: float = 0.0) -> list[tuple[float, float, str]]:
    """[(start, end, "line1\\nline2")] with every cue <= max_lines lines of <= max_chars, between min_dur and
    max_dur long (min_dur is relaxed only when neighbours leave no room), no overlaps, shifted by `offset`."""
    words: list[tuple[float, float, str]] = []
    for seg in segments:
        words.extend(_words_of(seg))
    cap = max_chars * max_lines   # a token that cannot fit a cue (long URL, hash) is cut with an ellipsis
    words = [(a, b, t if len(t) <= cap else t[:cap - 1] + "\u2026") for a, b, t in words]
    words.sort(key=lambda w: w[0])
    raw: list[list] = []   # [start, end, [words]]
    cur: list[tuple[float, float, str]] = []

    def flush() -> None:
        nonlocal cur
        if cur:
            raw.append([cur[0][0], min(cur[-1][1], cur[0][0] + max_dur), [w[2] for w in cur]])
            cur = []

    for w in words:
        if cur:
            text = " ".join(x[2] for x in cur) + " " + w[2]
            gap = w[0] - cur[-1][1]
            too_long = w[1] - cur[0][0] > max_dur
            prev = cur[-1][2]
            soft = cur[-1][1] - cur[0][0] >= min_dur
            if (gap > WORD_GAP or too_long or not _fits(text, max_chars, max_lines)
                    or (prev.endswith(SENTENCE_END) and soft and len(" ".join(x[2] for x in cur)) > max_chars // 3)
                    or (prev.endswith(CLAUSE_END) and soft and len(" ".join(x[2] for x in cur)) > max_chars * (max_lines - 0.5))):
                flush()
        cur.append(w)
    flush()
    cues = _enforce_min(raw, max_chars, max_lines, max_dur, min_dur)
    out: list[tuple[float, float, str]] = []
    for a, b, toks in cues:
        lines = wrap_lines(" ".join(toks), max_chars, max_lines)
        if lines:
            out.append((a + offset, b + offset, "\n".join(lines)))
    return out


def _enforce_min(raw: list[list], max_chars: int, max_lines: int, max_dur: float, min_dur: float) -> list[list]:
    """Lengthen short cues into the gap after them, merge into a neighbour, else push the neighbour later."""
    cues = [list(c) for c in raw]
    i = 0
    while i < len(cues):
        a, b, toks = cues[i]
        if b - a >= min_dur - 1e-9:
            i += 1
            continue
        nxt = cues[i + 1][0] if i + 1 < len(cues) else float("inf")
        b2 = min(a + min_dur, nxt)
        if b2 - a >= min_dur - 1e-9:
            cues[i][1] = b2
            i += 1
            continue
        cues[i][1] = b2
        if i + 1 < len(cues):  # merge into the next cue when it still fits
            n = cues[i + 1]
            joined = " ".join([*toks, *n[2]])
            if n[1] - a <= max_dur and _fits(joined, max_chars, max_lines):
                cues[i + 1] = [a, n[1], [*toks, *n[2]]]
                del cues[i]
                continue
        if i > 0:  # else into the previous cue
            p = cues[i - 1]
            joined = " ".join([*p[2], *toks])
            if cues[i][1] - p[0] <= max_dur and _fits(joined, max_chars, max_lines):
                cues[i - 1] = [p[0], cues[i][1], [*p[2], *toks]]
                del cues[i]
                continue
        if i + 1 < len(cues):  # push the next cue later so this one can reach min_dur
            n = cues[i + 1]
            new_start = a + min_dur
            if n[1] - new_start >= min_dur - 1e-9:
                cues[i][1] = new_start
                cues[i + 1][0] = new_start
        i += 1
    return cues
