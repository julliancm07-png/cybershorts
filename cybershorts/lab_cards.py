"""Lab walkthrough title cards as ASS text (pure: no I/O). The gradient background PNG comes from
recap_render.render_background; these events are burned over it by the final encode's `ass=` filter.

Design space is 1920x1080 (the card size); libass scales PlayRes to the real frame. Every function has a
`*_layout` twin returning (events, boxes) where boxes are the (x, y, w, h) rectangles of the visible elements
in design pixels, so tests can check that nothing leaves the frame (and that the outro stays in the top 40%,
because YouTube's end-screen elements cover the lower part and cannot be set through the API).
"""
from __future__ import annotations

from . import recap_scenes as S
from .recap_newsroom import _header

W, H = 1920, 1080
OUTRO_MAX_Y = 0.40          # outro content must end above this fraction of the height
THUMB_WORDS = 4


def _fade(a: int = 350, b: int = 350) -> str:
    return f"\\fad({a},{b})"


def _clean(lines) -> list[str]:
    return [x for x in lines if x]


def _doc(cfg, events, w: int = W, h: int = H) -> str:
    head = _header(S.theme(cfg).font)
    if (w, h) != (W, H):
        head = head.replace(f"PlayResX: {W}", f"PlayResX: {w}").replace(f"PlayResY: {H}", f"PlayResY: {h}")
    return head + "\n".join(events) + "\n"


def intro_layout(cfg, title, channel, handle, seconds: float):
    """LAB pill, 2-line title, channel (+ handle) line, fading in and out."""
    th = S.theme(cfg)
    s, e = 0.0, max(0.1, float(seconds))
    L = lambda f, *a, **k: f(*a, lo=s, hi=e, **k)  # noqa: E731
    cx = W / 2
    ev: list = []
    boxes: list[tuple[float, float, float, float]] = []
    fad = _fade(350, 350)

    pw, ph, py = 220.0, 78.0, 250.0
    ev.append(L(S.rr, cx - pw / 2, py, pw, ph, ph / 2, th.accent, s, e, layer=22, extra=fad))
    ev.append(L(S.tx, cx, py + ph / 2, "LAB", 54, th.ink, s, e, an=5, layer=23, font=th.font, extra=fad))
    boxes.append((cx - pw / 2, py, pw, ph))

    t = " ".join(str(title or "Lab walkthrough").split())
    lines, size = S.fit_text(t, 1560, 104, min_size=60, max_lines=2, factor=0.60, caps=1.0)
    ty = py + ph + 50
    tw = max(S.est_w(l, size, 0.60, 1.0) for l in lines)
    ev.append(L(S.tx, cx, ty, S._join(lines), size, th.white, s, e, an=8, layer=23, font=th.font, extra=fad))
    th_h = S._text_h(len(lines), size)
    boxes.append((cx - tw / 2, ty, tw, th_h))

    y = ty + th_h + 60
    ch = " ".join(str(channel or "").split())
    if ch:
        cl, csz = S.fit_text(ch, 1400, 46, min_size=28, factor=0.60, caps=1.0)
        ev.append(L(S.tx, cx, y, cl[0], csz, th.accent, s + 0.2, e, an=8, layer=23, font=th.font, extra=fad))
        boxes.append((cx - S.est_w(cl[0], csz, 0.60, 1.0) / 2, y, S.est_w(cl[0], csz, 0.60, 1.0), csz * S.LINE_H))
        y += csz * S.LINE_H + 12
    hd = " ".join(str(handle or "").split())
    if hd:
        hl, hsz = S.fit_text(hd, 1400, 34, min_size=22, factor=0.60, caps=1.0)
        ev.append(L(S.tx, cx, y, hl[0], hsz, th.grey, s + 0.3, e, bold=0, an=8, layer=23, font=th.font, extra=fad))
        boxes.append((cx - S.est_w(hl[0], hsz, 0.60, 1.0) / 2, y, S.est_w(hl[0], hsz, 0.60, 1.0), hsz * S.LINE_H))
    return _clean(ev), boxes


def intro_ass(cfg, title, channel, handle, seconds: float) -> str:
    return _doc(cfg, intro_layout(cfg, title, channel, handle, seconds)[0])


def outro_layout(cfg, handle, seconds: float, line: str = ""):
    """SUBSCRIBE pill, handle, one line; everything above 0.40 H (end-screen elements sit below)."""
    th = S.theme(cfg)
    s, e = 0.0, max(0.1, float(seconds))
    L = lambda f, *a, **k: f(*a, lo=s, hi=e, **k)  # noqa: E731
    cx = W / 2
    ev: list = []
    boxes: list[tuple[float, float, float, float]] = []
    pw, ph, py = 760.0, 120.0, 70.0
    pop = S._pop(0.35, 60)
    ev.append(L(S.rr, cx - pw / 2, py, pw, ph, 34, th.red, s + 0.1, e, layer=22, center=True, extra=pop))
    ev.append(L(S.tx, cx, py + ph / 2, "SUBSCRIBE", 80, th.white, s + 0.1, e, an=5, layer=23, font=th.font, extra=pop))
    boxes.append((cx - pw / 2, py, pw, ph))
    y = py + ph + 36
    hd = " ".join(str(handle or "").split())
    if hd:
        hl, hsz = S.fit_text(hd, 1500, 62, min_size=28, factor=0.60, caps=1.0)
        w = S.est_w(hl[0], hsz, 0.60, 1.0)
        ev.append(L(S.tx, cx, y, hl[0], hsz, th.accent, s + 0.5, e, an=8, layer=23, font=th.font, extra=_fade(300, 300)))
        boxes.append((cx - w / 2, y, w, hsz * S.LINE_H))
        y += hsz * S.LINE_H + 20
    ln = " ".join(str(line or "").split())
    if ln:
        ll, lsz = S.fit_text(ln, 1500, 38, min_size=24, factor=0.60, caps=1.0)
        w = S.est_w(ll[0], lsz, 0.60, 1.0)
        ev.append(L(S.tx, cx, y, ll[0], lsz, th.grey, s + 0.8, e, bold=0, an=8, layer=23, font=th.font,
                    extra=_fade(300, 300)))
        boxes.append((cx - w / 2, y, w, lsz * S.LINE_H))
    return _clean(ev), boxes


def outro_ass(cfg, handle, seconds: float, line: str = "") -> str:
    return _doc(cfg, outro_layout(cfg, handle, seconds, line)[0])


def thumbnail_layout(cfg, text: str, *, w: int = 1280, h: int = 720, label: str = "LAB"):
    """Text in the right half below the channel logo (top-right corner): LAB pill, then up to 3 big lines."""
    th = S.theme(cfg)
    k = h / 1080.0
    s, e = 0.0, 10.0
    L = lambda f, *a, **k2: f(*a, lo=s, hi=e, **k2)  # noqa: E731
    x0, x1 = 0.50 * w, 0.935 * w
    ev: list = []
    boxes: list[tuple[float, float, float, float]] = []
    y = 0.27 * h
    lab = " ".join(str(label or "").split())
    if lab:
        pw, ph = S.est_w(lab, 64 * k, 0.66, 1.0) + 70 * k, 100 * k
        ev.append(L(S.rr, x0, y, pw, ph, ph / 2, th.accent, s, e, layer=22))
        ev.append(L(S.tx, x0 + pw / 2, y + ph / 2, lab, 64 * k, th.ink, s, e, an=5, layer=23, font=th.font))
        boxes.append((x0, y, pw, ph))
        y += ph + 24 * k
    words = " ".join(str(text or "").upper().split()).split(" ")
    t = " ".join(words[:THUMB_WORDS]).strip()
    if t:
        avail_h = 0.955 * h - y
        lines, size = S.fit_text(t, x1 - x0, 170 * k, min_size=60 * k, max_lines=3, factor=0.62, caps=1.0)
        while S._text_h(len(lines), size) > avail_h and size > 40 * k:
            size -= 4
            lines, size = S.fit_text(t, x1 - x0, size, min_size=40 * k, max_lines=3, factor=0.62, caps=1.0)
        body = "\\N".join(S._esc(l) for l in lines)
        hw = max(S.est_w(l, size, 0.62, 1.0) for l in lines)
        ev.append(L(S.tx, x0, y, body, size, th.kw, s, e, an=7, layer=23, font=th.font, raw=True,
                    extra=f"\\bord{max(4, int(size / 12))}\\3c&H000000&"))
        boxes.append((x0, y, hw, S._text_h(len(lines), size)))
    return _clean(ev), boxes


def thumbnail_ass(cfg, text: str, *, w: int = 1280, h: int = 720, label: str = "LAB") -> str:
    return _doc(cfg, thumbnail_layout(cfg, text, w=w, h=h, label=label)[0], w, h)
