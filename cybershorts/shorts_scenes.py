"""Shorts v2 motion scenes (1080x1920): scrim, vertical scam/flow builders, Worry Meter, event assembly and the
pure scheduler. Geometry and colours come from design/shorts-v2/mock.py. Builders return ASS ``Dialogue:`` lines
without trailing newlines; every scene stays inside the band y 280-1300 (the area between the watermark and the
captions)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from . import captions, recap_scenes as RS
from .recap_scenes import BAR, Box, LINE_H, Theme, ev, fit_text, rr, tx

__all__ = ["scrim", "vscam", "vflow", "BOXES", "VBUILDERS", "worry_meter", "events", "schedule", "BAND",
           "Motion", "motion_cfg", "animate", "blur_windows"]

BAND = (280, 1300)
WHITE, GREY = "&HFFFFFF&", "&HDDDDDD&"
AMBER, DIM = "&H00A5FF&", "&H5A4436&"
PHONE_BG, PHONE_BUBBLE, PHONE_RULE, LABEL_RED = "&H0A0705&", "&H3A2516&", "&H3A2C24&", "&H2F2FD0&"
CHIP_RED = "&H3B30FF&"


def _L(s, e):
    return lambda f, *a, **k: f(*a, lo=s, hi=e, **k)


def _clean(lines) -> list[str]:
    return [x for x in lines if x]


# ---------------------------------------------------------------- motion
@dataclass(frozen=True)
class Motion:
    in_ms: int
    out_ms: int
    stagger_ms: int
    slide_px: float
    rise_px: float  # round(0.4 * slide_px)


def motion_cfg(cfg) -> Motion | None:
    """Motion settings, or None unless ``shorts_v2.motion`` is exactly True (missing key = static)."""
    try:
        if cfg.get("shorts_v2.motion", False) is not True:
            return None

        def num(key, default, lo, hi):
            try:
                v = float(cfg.get(f"shorts_v2.{key}", default))
            except (TypeError, ValueError):
                v = float(default)
            if v != v:
                v = float(default)
            return min(hi, max(lo, v))

        slide = num("slide_px", 60, 0, 120)
        return Motion(int(round(num("ease_in_ms", 350, 150, 800))), int(round(num("ease_out_ms", 300, 150, 600))),
                      int(round(num("stagger_ms", 70, 0, 150))), slide, float(round(0.4 * slide)))
    except Exception:  # noqa: BLE001
        return None


_ARM = 20000  # far \org distance, px: eased \frz around it is a clean vertical shift (probed in libass)
_NOSLIDE = "\\noslide"  # inert marker from worry_meter: fade only, no slide, no stagger; stripped by animate
_DLG = re.compile(r"^Dialogue: (\d+),([^,]+),([^,]+),Default,,0,0,0,,\{([^{}]*)\}(.*)$", re.S)
_POS = re.compile(r"\\pos\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)")
_MOVE = re.compile(r"\\move\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*"
                   r"(?:,\s*(-?\d+)\s*,\s*(-?\d+)\s*)?\)")
_AN = re.compile(r"\\an(\d)")
_FAD = re.compile(r"\\fad\(\s*(\d+)\s*,\s*(\d+)\s*\)")
_CLIP = re.compile(r"\\clip\(\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*\)")
_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_POP_IN = re.compile(r"\\fscx(\d+)\\fscy(\d+)\\t\(0,(\d+),\\fscx100\\fscy100\)")
_POP_OVER = re.compile(r"\\t\(0,(\d+),\\fscx(\d+)\\fscy(\d+)\)\\t\(\1,(\d+),\\fscx100\\fscy100\)")
_PANEL_AREA = 120_000


def _cs(t: str) -> int:
    h, m, rest = t.strip().split(":")
    sec, c = rest.split(".")
    return ((int(h) * 60 + int(m)) * 60 + int(sec)) * 100 + int(c.ljust(2, "0")[:2])


def _fmt_cs(cs: int) -> str:
    h, rem = divmod(max(0, cs), 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _n(v: float) -> str:
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 else f"{v:.1f}"


def _deg(px: float) -> str:
    return f"{px / _ARM * 57.29578:.5f}"


class _Ln:
    __slots__ = ("i", "layer", "st", "en", "block", "rest", "x", "y", "an", "move", "clip", "panel", "chain",
                 "box", "noslide")

    def __init__(self, i, layer, st, en, block, rest):
        self.i, self.layer, self.st, self.en, self.block, self.rest = i, layer, st, en, block, rest
        self.chain = None  # "head" | "mid" | "tail"
        self.move = None
        self.panel = False
        self.box = None  # absolute (x0, y0, x1, y1) of a \p1 drawing
        self.noslide = False


def _parse(i: int, line: str) -> _Ln | None:
    mt = _DLG.match(line) if isinstance(line, str) else None
    if not mt:
        return None
    ln = _Ln(i, int(mt.group(1)), _cs(mt.group(2)), _cs(mt.group(3)), mt.group(4), mt.group(5))
    blk = ln.block
    mv, ps = _MOVE.search(blk), _POS.search(blk)
    if mv:
        x1, y1, x2, y2 = (float(mv.group(k)) for k in range(1, 5))
        t1 = int(mv.group(5)) if mv.group(5) is not None else 0
        t2 = int(mv.group(6)) if mv.group(6) is not None else 0
        ln.move = (x1, y1, x2, y2, t1, t2, mv.group(0))
        ln.x, ln.y = x2, y2
    elif ps:
        ln.x, ln.y = float(ps.group(1)), float(ps.group(2))
    else:
        return None
    a = _AN.search(blk)
    ln.an = int(a.group(1)) if a else 7
    ln.clip = bool(_CLIP.search(blk))
    if _NOSLIDE in blk:
        ln.noslide = True
        ln.block = blk = blk.replace(_NOSLIDE, "")
    if re.search(r"\\p[1-9]", blk):
        nums = [float(v) for v in _NUM.findall(ln.rest.split("{", 1)[0])]
        xs, ys = nums[0::2], nums[1::2]
        if xs and ys:
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            ln.panel = w * h >= _PANEL_AREA
            col, row = (ln.an - 1) % 3, (ln.an - 1) // 3  # 0 left/centre/right, 0 bottom/middle/top
            x0 = ln.x + min(xs) if col == 0 else ln.x - w / 2 if col == 1 else ln.x - w
            y0 = ln.y + min(ys) if row == 2 else ln.y - h / 2 if row == 1 else ln.y - h
            ln.box = (x0, y0, x0 + w, y0 + h)
    return ln


def _tame_pops(blk: str) -> str:
    def solo(mt):
        v = int(mt.group(1))
        if v >= 100:
            return mt.group(0)
        k = max(v, 88)
        return f"\\fscx{k}\\fscy{k}\\t(0,{max(int(mt.group(3)), 300)},0.5,\\fscx100\\fscy100)"

    blk = _POP_IN.sub(solo, blk)
    return _POP_OVER.sub(lambda mt: f"\\fscx88\\fscy88\\t(0,{max(int(mt.group(4)), 300)},0.5,"
                                    f"\\fscx100\\fscy100)", blk)


def _set_fad(blk: str, fin: int, fout: int) -> str:
    new = f"\\fad({fin},{fout})"
    if _FAD.search(blk):
        seen = []

        def rep(mt):
            if seen:
                return ""
            seen.append(1)
            return new

        return _FAD.sub(rep, blk)
    return blk[:-3] + new + "\\p1" if blk.endswith("\\p1") else blk + new


def _apply(ln: _Ln, m: Motion, e_cs: int, *, delay_cs: int, chain: str | None) -> str:
    blk = ln.block
    st = ln.st + delay_cs
    T = max(1, (ln.en - st) * 10)
    exits = ln.en >= e_cs - 1 and chain in (None, "tail")
    out = min(m.out_ms, T // 2) if exits else 0
    inn = min(m.in_ms, max(1, T - out))
    old_fad = _FAD.search(blk)
    fin = min(int(round(0.8 * inn)), max(0, T - out))
    dy, d = 0.0, inn
    anchor = ln.move[6] if ln.move else _POS.search(blk).group(0)
    if not ln.clip and not ln.noslide and chain is None and m.slide_px > 0:
        if ln.move is None:
            dy = m.slide_px
        else:
            x1, y1, x2, y2, t1, t2, _ = ln.move
            if x1 == x2 and y1 > y2:
                dy, d = y1 - y2, min(max(m.in_ms, t2 - t1), T)
                anchor_new = f"\\pos({_n(x2)},{_n(y2)})"
                blk = blk.replace(anchor, anchor_new, 1)
                anchor = anchor_new
    ins = ""
    if dy > 0:
        ins = f"\\org({_n(ln.x - _ARM)},{_n(ln.y)})\\frz-{_deg(dy)}\\t(0,{d},0.5,\\frz0)"
    if exits and m.rise_px > 0:
        if dy <= 0:
            ins += f"\\org({_n(ln.x - _ARM)},{_n(ln.y)})"
        ins += f"\\t({T - out},{T},2,\\frz{_deg(m.rise_px)})"
        if ln.clip:
            # the exit clip \t must come after the builder's own \clip / \t(..\clip..), or it is overridden
            last = list(_CLIP.finditer(blk))[-1]
            pos = last.end() + (1 if blk[last.end():last.end() + 1] == ")" else 0)
            x0, y0, x1, y1 = (int(v) for v in last.groups())
            cl = f"\\t({T - out},{T},2,\\clip({x0},{y0 - int(round(m.rise_px))},{x1},{y1}))"
            blk = blk[:pos] + cl + blk[pos:]
    if ins:
        blk = blk.replace(anchor, anchor + ins, 1)
    if chain == "head" and old_fad and fin == int(round(0.8 * inn)):
        fin = min(int(old_fad.group(1)), max(0, T - out))
    blk = _set_fad(blk, fin if chain != "tail" else 0, out)
    blk = _tame_pops(blk)
    return (f"Dialogue: {ln.layer},{_fmt_cs(st)},{_fmt_cs(ln.en)},Default,,0,0,0,,{{{blk}}}{ln.rest}")


def animate(lines: list[str], s: float, e: float, m: Motion) -> list[str]:
    """Add entrance/exit motion to builder lines (pure; returns ``lines`` unchanged on any internal error)."""
    try:
        return _animate(list(lines), s, e, m)
    except Exception:  # noqa: BLE001
        return [ln.replace(_NOSLIDE, "") if isinstance(ln, str) else ln for ln in lines]


def _cap_delay(p: _Ln, ms: float, m: Motion) -> int:
    """Stagger delay in cs: at most 4 steps and never more than the line can spare."""
    dur = (p.en - p.st) / 100
    d = min(ms / 1000, 4 * m.stagger_ms / 1000, max(0.0, dur - (m.in_ms + m.out_ms) / 1000 - 0.05))
    return int(round(d * 100))


def _animate(lines: list[str], s: float, e: float, m: Motion) -> list[str]:
    out = list(lines)
    e_cs = int(round(float(e) * 100))
    parsed = [p for p in (_parse(i, ln) for i, ln in enumerate(lines)) if p is not None]
    # chains: same layer/anchor/an, each line ending where the next starts
    groups: dict[tuple, list[_Ln]] = {}
    for p in parsed:
        groups.setdefault((p.layer, p.x, p.y, p.an), []).append(p)
    for g in groups.values():
        g.sort(key=lambda p: (p.st, p.i))
        run = [g[0]]
        for p in g[1:] + [None]:
            if p is not None and run[-1].en == p.st:
                run.append(p)
                continue
            if len(run) >= 2:
                for k, q in enumerate(run):
                    q.chain = "head" if k == 0 else "tail" if k == len(run) - 1 else "mid"
            run = [p] if p is not None else []
    # stagger ranks per start time (non-chain, sliding lines); fade-only lines never wait
    by_start: dict[int, list[_Ln]] = {}
    for p in parsed:
        if p.chain is None and not p.noslide:
            by_start.setdefault(p.st, []).append(p)
    delay: dict[int, int] = {}
    for grp in by_start.values():
        has_panel = any(p.panel for p in grp)
        ys = sorted({int(p.y // 48) for p in grp if not p.panel})
        for p in grp:
            rank = 0 if p.panel else ys.index(int(p.y // 48)) + (1 if has_panel else 0)
            delay[p.i] = _cap_delay(p, rank * m.stagger_ms, m)
    # text never starts before the drawing (card) it sits on, whatever its y bucket
    boxes = [q for q in parsed if q.box is not None]
    for p in parsed:
        if p.i not in delay or p.box is not None:
            continue
        for q in boxes:
            x0, y0, x1, y1 = q.box
            if q.st <= p.st and x0 <= p.x <= x1 and y0 <= p.y <= y1:
                need = (q.st + delay.get(q.i, 0) - p.st) * 10
                if need > delay[p.i] * 10:
                    delay[p.i] = _cap_delay(p, need, m)
    for p in parsed:
        if p.chain == "mid":
            continue
        out[p.i] = _apply(p, m, e_cs, delay_cs=delay.get(p.i, 0), chain=p.chain)
    return [x.replace(_NOSLIDE, "") for x in out]


# ---------------------------------------------------------------- scrim
SCRIM_TOP = 210  # keeps the top watermark logo undimmed


def scrim(s: float, e: float, W: int, H: int, opacity: float = 0.6,
          fade: tuple[int, int] | None = None) -> list[str]:
    """Dark veil under a scene from y=210 down (layer 0, emitted before every other event so captions, handle
    and title stay above it). ``fade=(in_ms, out_ms)`` replaces the ``\\fad`` with an eased alpha ramp in and out."""
    try:
        op = min(1.0, max(0.0, float(opacity)))
    except (TypeError, ValueError):
        op = 0.6
    alpha = f"&H{int(round((1 - op) * 255)):02X}&"
    if fade is None:
        anim = f"\\1a{alpha}\\fad(200,150)"
    else:
        dur = max(1, int(round((float(e) - float(s)) * 1000)))
        fi, fo = max(1, int(fade[0])), max(1, int(fade[1]))
        fo = min(fo, dur)
        anim = f"\\1a&HFF&\\t(0,{fi},0.5,\\1a{alpha})\\t({dur - fo},{dur},2,\\1a&HFF&)"
    body = (f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H0B0705&{anim}\\p1}}"
            f"m 0 {SCRIM_TOP} l {int(W)} {SCRIM_TOP} {int(W)} {int(H)} 0 {int(H)}{{\\p0}}")
    return _clean([ev(0, s, e, body)])


# ---------------------------------------------------------------- scam (vertical phone)
def _chip_row(flags: list[str]) -> tuple[list[str], int, list[int]]:
    """Largest font 40->28 at which the upper-cased chips fit 960 px, dropping the last flag otherwise."""
    flags = list(flags)
    while flags:
        for fs in range(40, 27, -2):
            widths = [int(fs + len(f) * fs * 0.65) for f in flags]
            if sum(widths) + 20 * (len(flags) - 1) <= 960:
                return flags, fs, widths
        flags.pop()
    return [], 40, []


def vscam(sc, s: float, e: float, th: Theme) -> list[str]:
    body = str(sc.get("body") or "").replace("{link}", BAR).strip()
    if not body:
        return []
    L = _L(s, e)
    email = str(sc.get("channel") or "sms").lower() == "email"
    out = [L(rr, 270, 290, 540, 64, 32, LABEL_RED, s, e, layer=6, extra="\\fad(200,0)"),
           L(tx, 540, 322, "EXAMPLE SCAM MESSAGE", 30, WHITE, s, e, an=5, layer=7, font=th.font),
           L(rr, 190, 380, 700, 760, 60, PHONE_BG, s, e, layer=4, extra="\\bord4\\3c" + DIM + "\\fad(200,0)"),
           L(rr, 480, 405, 120, 14, 7, DIM, s, e, layer=5)]
    sender = str(sc.get("sender") or "").strip()
    sl, ssz = fit_text(sender, 560, 40, min_size=24, factor=0.62)
    if sl:
        out.append(L(tx, 540, 470, sl[0], ssz, WHITE, s, e, an=5, layer=6, font=th.font))
    out.append(L(rr, 230, 520, 620, 3, 1, PHONE_RULE, s, e, layer=5))
    by = 560
    subj = str(sc.get("subject") or "").strip() if email else ""
    if subj:
        sj, jsz = fit_text("Subject: " + subj, 600, 30, min_size=20, factor=0.62)
        out.append(L(tx, 540, 548, sj[0], jsz, th.grey, s + 0.2, e, an=5, layer=6, font=th.font))
        by = 585
    lines, fs = fit_text(body, 490, 44, min_size=30, max_lines=5, factor=0.60)
    lh = fs * 1.41
    bh = len(lines) * lh + 82
    out.append(L(rr, 230, by, 560, bh, 34, PHONE_BUBBLE, s + 0.3, e, layer=5, center=True,
                 extra="\\fad(200,0)\\t(0,200,\\fscx104\\fscy104)\\t(200,320,\\fscx100\\fscy100)"))
    for i, ln in enumerate(lines):
        txt = RS._esc(ln).replace(BAR, f"{{\\1c{CHIP_RED}}}{BAR}{{\\1c{WHITE}}}")
        out.append(L(tx, 265, by + 35 + i * lh, txt, fs, WHITE, s + 0.3, e, bold=0, an=7, layer=6,
                     font=th.font, raw=True))
    flags = [str(f).strip().upper() for f in (sc.get("flags") or []) if str(f).strip()][:3]
    flags, cfs, widths = _chip_row(flags)
    if flags:
        total = sum(widths) + 20 * (len(flags) - 1)
        x = 540 - total / 2
        for i, (f, w) in enumerate(zip(flags, widths)):
            st = s + 1.0 + 0.5 * i
            out.append(L(rr, x, 1180, w, 90, 45, CHIP_RED, st, e, layer=6, center=True,
                         extra="\\fad(120,0)\\t(0,140,\\fscx118\\fscy118)\\t(140,260,\\fscx100\\fscy100)"))
            out.append(L(tx, x + w / 2, 1225, f, cfs, WHITE, st, e, an=5, layer=7, font=th.font))
            x += w + 20
    return _clean(out)


# ---------------------------------------------------------------- flow (vertical stack)
def vflow(sc, s: float, e: float, th: Theme) -> list[str]:
    nodes = [n for n in (sc.get("nodes") or []) if isinstance(n, dict) and str(n.get("label") or "").strip()][:4]
    if len(nodes) < 2:
        return []
    L = _L(s, e)
    n = len(nodes)
    arrows = list(sc.get("arrows") or [])
    fixed = re.sub(r"^\s*fixed\s+in\s+", "", str(sc.get("fixed_in") or ""), flags=re.I).strip()
    nh, nw = 150, 760
    g = {2: 110, 3: 80, 4: 56}[n]
    pill_h, pill_gap = 64, 30
    total = n * nh + (n - 1) * g + ((pill_gap + pill_h) if fixed else 0)
    top = 350 + max(0, (880 - total) / 2)
    cx = 540
    out = []
    ttl, tsz = fit_text(str(sc.get("title") or "").upper(), 880, 34, min_size=22, factor=0.66)
    if ttl:
        out.append(L(tx, cx, 296, ttl[0], tsz, th.accent, s, e, an=8, layer=4, font=th.font, extra="\\fad(200,0)"))
    steps = n + (n - 1) + (1 if fixed else 0)
    r0, r1 = RS._span(s, e, 0.75, 0.3)
    dt = (r1 - r0) / steps
    k = 0
    for i, nd in enumerate(nodes):
        y = top + i * (nh + g)
        t0 = r0 + k * dt
        k += 1
        col = th.red if i == 0 else th.bar if i == n - 1 and n > 2 else th.accent
        out.append(L(rr, cx - nw / 2, y, nw, nh, 24, th.card, t0, e, layer=4, center=True,
                     extra=f"\\bord4\\3c{col}\\3a&H00&{RS._pop()}"))
        lab, lsz = fit_text(str(nd["label"]).strip(), nw - 60, 46, min_size=28, max_lines=2, factor=0.66,
                            split_words=False)
        sub, ssz = fit_text(str(nd.get("sub") or "").strip(), nw - 60, 30, min_size=20, max_lines=1, factor=0.60,
                            split_words=False)
        ly = y + nh / 2 - (22 if sub else 0)
        out.append(L(tx, cx, ly - lsz * LINE_H / 2 * (len(lab) - 1), RS._join(lab), lsz, WHITE, t0, e, an=5,
                     layer=5, font=th.font, extra=RS._pop()))
        if sub:
            out.append(L(tx, cx, y + nh / 2 + 34, sub[0], ssz, th.grey, t0, e, bold=0, an=5, layer=5,
                         font=th.font, extra=RS._pop()))
        if i < n - 1:
            t1 = r0 + k * dt
            k += 1
            ay, ah = y + nh + 6, g - 12
            ax = cx - 18
            shaft = (f"m 13 0 l 23 0 l 23 {ah - 18} l 36 {ah - 18} l 18 {ah} l 0 {ah - 18} l 13 {ah - 18}")
            grow = RS._clip_grow(ax, ay, ax + 37, ay + ah + 1, min(0.5, dt * 0.9), vertical=True)
            out.append(L(ev, 4, t1, e, f"{{\\an7\\pos({ax:.0f},{ay:.0f})\\bord0\\shad0\\1c{th.red}{grow}\\p1}}"
                                       f"{shaft}{{\\p0}}"))
            al = str(arrows[i]).strip() if i < len(arrows) else ""
            if al:
                ll, lsz2 = fit_text(al, 300, 26, min_size=18, factor=0.62)
                out.append(L(tx, cx + 34, ay + ah / 2, ll[0], lsz2, th.red, t1 + 0.15, e, an=4, layer=5,
                             font=th.font, extra="\\fad(150,0)"))
    if fixed:
        t0 = r0 + k * dt
        fl, fsz = fit_text("✓ Fixed in " + fixed, 800, 34, min_size=22, factor=0.62)
        bw = min(880, RS.est_w(fl[0], fsz, 0.62) + 70)
        py = top + n * nh + (n - 1) * g + pill_gap
        out.append(L(rr, cx - bw / 2, py, bw, pill_h, 32, th.green, t0, e, alpha="&H30&", layer=4, center=True,
                     extra=RS._pop()))
        out.append(L(tx, cx, py + pill_h / 2, fl[0], fsz, WHITE, t0, e, an=5, layer=5, font=th.font,
                     extra=RS._pop()))
    return _clean(out)


# ---------------------------------------------------------------- boxes and builders
BOXES = {
    "scam": Box(60, 280, 960, 1020),
    "flow": Box(60, 280, 960, 1020),
    "stat": Box(60, 420, 960, 760),
    "terminal": Box(60, 380, 960, 800),
    "cve": Box(60, 380, 960, 800),
    "headline": Box(60, 520, 960, 520),
}


def _stat(sc, s, e, th):
    return RS.stat(sc, BOXES["stat"], s, e, th)


def _terminal(sc, s, e, th):
    return RS.terminal(sc, BOXES["terminal"], s, e, th)


def _cve(sc, s, e, th):
    return RS.cve(sc, BOXES["cve"], s, e, th)


def _headline(sc, s, e, th):
    sc2 = dict(sc)
    sc2["title"] = sc.get("text") or sc.get("title") or sc.get("headline") or ""
    return RS.headline(sc2, BOXES["headline"], s, e, th)


VBUILDERS = {"scam": vscam, "flow": vflow, "stat": _stat, "terminal": _terminal, "cve": _cve,
             "headline": _headline}


# ---------------------------------------------------------------- worry meter
def worry_meter(wm: dict, s: float, e: float, th: Theme, W: int = 1080, motion: bool = False) -> list[str]:
    try:
        level = max(1, min(5, int(wm.get("level"))))
    except (TypeError, ValueError):
        return []
    L = _L(s, e)
    cx = W / 2
    col = [th.green, th.green, AMBER, th.red, th.red][level - 1]
    out = [L(rr, cx - 450, 380, 900, 560, 36, th.panel, s, e, alpha="&H18&", layer=5),
           L(tx, cx, 450, "SHOULD YOU WORRY?", 64, WHITE, s, e, an=5, layer=7, font=th.font)]
    b0 = s + (0.25 if motion else 0.0)  # motion: blocks start after the panel is on its way in
    for i in range(5):
        x = cx - 390 + i * 160
        on = i < level
        if motion:
            xi = int(round(x))
            extra = (f"\\clip({xi},690,{xi + 140},690)\\t(0,300,0.5,\\clip({xi},540,{xi + 140},690))"
                     if on else "")
        else:
            extra = "\\fad(120,0)\\t(0,120,\\fscx115\\fscy115)\\t(120,240,\\fscx100\\fscy100)" if on else ""
        if motion and not on:
            extra = _NOSLIDE  # unlit blocks only fade in; no slide, no stagger
        out.append(L(rr, x, 540, 140, 150, 20, col if on else DIM, b0 + 0.15 * i, e, layer=6, center=True,
                     extra=extra))
    if motion:  # N/5 counts up as each block starts; the last frame stays until the end
        for k in range(level):
            out.append(L(tx, cx, 760, f"{k + 1}/5", 120, col, b0 + 0.15 * k, e if k == level - 1 else b0 + 0.15 * (k + 1),
                         an=5, layer=7, font=th.font, extra=_NOSLIDE))
    else:
        out.append(L(tx, cx, 760, f"{level}/5", 120, col, s + 0.8, e, an=5, layer=7, font=th.font))
    label = str(wm.get("label") or "").strip()
    if label:
        ll, lsz = fit_text(label, 840, 46, min_size=34, max_lines=2, factor=0.60)
        if ll:
            out.append(L(tx, cx, 870, RS._join(ll), lsz, GREY, s + 1.0, e, an=5, layer=7, font=th.font))
    action = str(wm.get("action") or "").strip()
    lines, asz = fit_text(action, 780, 50, min_size=38, max_lines=2, factor=0.60)
    if lines:
        out += [L(rr, cx - 450, 990, 900, 300, 36, "&H1E3A14&", s + 1.2, e, layer=5, extra="\\fad(200,0)"),
                L(tx, cx - 390, 1040, "DO THIS", 44, th.green, s + 1.2, e, an=7, layer=7, font=th.font)]
        for i, ln in enumerate(lines):
            out.append(L(tx, cx - 390, 1110 + i * 70, ln, asz, WHITE, s + 1.3, e, an=7, layer=7, font=th.font))
    return _clean(out)


# ---------------------------------------------------------------- events
def events(scenes, worry, cfg, W: int, H: int) -> tuple[list[str], list[str]]:
    """(under, over) Dialogue lines (no newlines): scrim veils, and the scene/meter builder lines.
    ``under`` must be emitted before all other events; ``over`` goes after them."""
    th = RS.theme(cfg)
    op = cfg.get("shorts_v2.scrim_opacity", 0.6)
    m = motion_cfg(cfg)
    fade = (m.in_ms, m.out_ms) if m else None
    under: list[str] = []
    out: list[str] = []
    for sc in scenes or []:
        fn = VBUILDERS.get(sc.get("type"))
        if not fn:
            continue
        s, e = float(sc["s"]), float(sc["e"])
        body = fn(sc, s, e, th)
        if body:
            under += scrim(s, e, W, H, op, fade=fade)
            out += animate(body, s, e, m) if m else body
    if worry:
        s, e = float(worry["s"]), float(worry["e"])
        body = worry_meter(worry, s, e, th, W, motion=bool(m))
        if body:
            under += scrim(s, e, W, H, op, fade=fade)
            out += animate(body, s, e, m) if m else body
    return under, out


def blur_windows(scenes, worry) -> list[tuple[float, float]]:
    """Sorted, merged (s, e) windows of every scene and the meter that ``events`` would build."""
    th = RS.theme(None)
    wins: list[tuple[float, float]] = []
    try:
        for sc in scenes or []:
            fn = VBUILDERS.get(sc.get("type"))
            if not fn:
                continue
            s, e = float(sc["s"]), float(sc["e"])
            if e > s and fn(sc, s, e, th):
                wins.append((s, e))
        if worry:
            s, e = float(worry["s"]), float(worry["e"])
            if e > s and worry_meter(worry, s, e, th):
                wins.append((s, e))
    except Exception:  # noqa: BLE001
        pass
    wins.sort()
    merged: list[tuple[float, float]] = []
    for s, e in wins:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


# ---------------------------------------------------------------- schedule
_LEN = {"scam": 4.5, "flow": 4.5, "cve": 4.0, "terminal": 4.0, "stat": 3.0, "headline": 2.5}


def _f(cfg, key, default):
    try:
        return float(cfg.get(f"shorts_v2.{key}", default))
    except (TypeError, ValueError):
        return float(default)


def _near(a: tuple[float, float], b: tuple[float, float], gap: float = 0.0) -> bool:
    """True when the intervals overlap or are closer than `gap`."""
    return a[0] < b[1] + gap and b[0] < a[1] + gap


def _cuts(cfg, beats, dur, ot, scenes, cut_max) -> list[float]:
    edges = [float(b) for b in (beats or [0.0])]
    if ot.get("end_card") is None:
        edges.append(dur)
    cuts: list[float] = []
    for a, b in zip(edges, edges[1:]):
        if cut_max > 0 and b - a > cut_max:
            k = int(math.ceil((b - a) / cut_max))
            cuts += [a + (b - a) * j / k for j in range(1, k)]
    fixed = list(cuts) + [float(x) for x in beats or []]
    for sc in sorted(scenes, key=lambda x: x["s"]):
        t = sc["s"]
        if 0 < t < dur and all(abs(t - c) >= 1.0 for c in fixed):
            cuts.append(t)
            fixed.append(t)
    return sorted(round(c, 2) for c in cuts)


def schedule(cfg, v2, *, words, script, beats, duration, ot, card=None) -> dict:
    """Pure timing of the v2 scenes, meter and cuts. See PLAN-shorts-v2.md "Timing"."""
    res = {"scenes": [], "worry": None, "cuts": []}
    try:
        return _schedule(cfg, v2 or {}, words, script, list(beats or []), float(duration), ot or {}, card, res)
    except Exception:  # noqa: BLE001
        return res


def _schedule(cfg, v2, words, script, beats, dur, ot, card, res) -> dict:
    allowed = cfg.get("shorts_v2.scenes", ["scam", "stat", "flow", "cve", "terminal", "headline"])
    allowed = set(allowed) if isinstance(allowed, (list, tuple, set)) else set(_LEN)
    scenes_max = int(_f(cfg, "scenes_max", 3))
    min_s, max_s = _f(cfg, "min_scene_s", 2.5), _f(cfg, "max_scene_s", 4.5)
    gap = _f(cfg, "footage_gap_s", 1.5)
    max_cover = _f(cfg, "max_cover", 0.5)
    w_min, w_max = _f(cfg, "worry_min_s", 3.5), _f(cfg, "worry_max_s", 6.0)
    cut_max = _f(cfg, "cut_max_s", 3.0)
    nb = len(beats)
    out_scenes: list[dict] = []
    punch = bool(cfg.get("shorts_v2.punch_in", True))

    def finish():
        res["scenes"] = sorted(out_scenes, key=lambda x: x["s"])
        res["cuts"] = _cuts(cfg, beats, dur, ot, res["scenes"], cut_max) if punch else []
        return res

    if nb < 3 or dur <= 0:
        return finish()

    blocked = [(0.0, max(float(ot.get("hook_end") or 0), float(ot.get("badge_end") or 0)) + 0.3),
               (float(ot.get("end_card") or beats[-1]), dur)]
    card_win = ot.get("card")
    placed: list[tuple[float, float]] = []
    covered = 0.0

    def ok(s, e, count_scene=True, start_only=False) -> bool:
        if e - s <= 0:
            return False
        if any((b[0] <= s < b[1]) if start_only else _near((s, e), b) for b in blocked):
            return False
        if any(_near((s, e), p, gap) for p in placed):
            return False
        if covered + (e - s) > max_cover * dur + 1e-9:
            return False
        if count_scene and len(out_scenes) >= scenes_max:
            return False
        return True

    # meter first: last body beat
    wm = v2.get("worry")
    if cfg.get("shorts_v2.worry_meter", True) and isinstance(wm, dict) and wm.get("level"):
        i = nb - 2
        ws = beats[i] + 0.15
        we = min(beats[i + 1] - 0.05, ws + w_max)
        on_card = bool(card_win) and _near((ws, we), (float(card_win[0]), float(card_win[1])))
        if we - ws >= w_min and not on_card and ok(ws, we, count_scene=False, start_only=True):
            res["worry"] = {"level": wm["level"], "label": wm.get("label") or "",
                            "action": wm.get("action") or "", "s": round(ws, 2), "e": round(we, 2)}
            placed.append((ws, we))
            covered += we - ws

    # cve replaces the data card
    if "cve" in allowed and card and card_win and captions._card_rows(card) and card.get("cve_id"):
        cs = float(card_win[0])
        ce = min(max(float(card_win[1]), cs + min_s), cs + max_s, beats[2])
        if ce - cs >= min_s and ok(cs, ce):
            out_scenes.append({"type": "cve", "para": 2, "cue": "", "card": card,
                               "s": round(cs, 2), "e": round(ce, 2)})
            placed.append((cs, ce))
            covered += ce - cs
            card_win = None
    if card_win:
        blocked.append((float(card_win[0]), float(card_win[1])))

    # LLM scenes
    from . import recap_visuals as RV
    ranges = None
    counts = captions.beat_ranges(script)
    if words and counts:
        sr = RV.story_word_ranges(words, script, [len(counts)])
        ranges = sr[0] if sr else None
    for sc in v2.get("scenes") or []:
        typ, para = sc.get("type"), sc.get("para")
        if typ not in _LEN or typ not in allowed:
            continue
        if not isinstance(para, int) or isinstance(para, bool) or not 2 <= para <= nb - 1:
            continue
        t = RV.cue_time(str(sc.get("cue") or ""), para, words, ranges) if ranges else None
        if t is None:
            t = beats[para - 1] + 0.4
        wstart, wend = beats[para - 1], beats[para]
        ln = min(max(_LEN[typ], min_s), max_s)
        s = max(t - 0.15, wstart)
        e = min(s + ln, wend)
        if e - s < min_s:
            s = max(wstart, e - ln)
            if e - s < min_s:
                continue
        if not ok(s, e):
            continue
        item = dict(sc)
        item.update({"s": round(s, 2), "e": round(e, 2)})
        out_scenes.append(item)
        placed.append((s, e))
        covered += e - s
    return finish()
