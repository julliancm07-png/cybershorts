# Shorts v2 motion plan

Everything is gated on `shorts_v2.motion` or on render receiving `blur_windows`. `recap_scenes.*` is not touched, so the recap goldens stay byte-identical. Footage cuts and punch-ins are unchanged.

## Findings
- Builder lines come out with absolute times clamped to [s, e]. Almost all of them start with a single `{\anN\pos(x,y)...}` block.
  - Exceptions are `\move` lines: `RS.headline` (a linear 28 px slide-up) and `RS.scam` flags (not used in Shorts).
  - Clip-reveal lines (`\clip` + `\t(\clip)`): flow arrows, terminal rows, the CVE bar and the headline bar.
  - Count-up chains (stat, cve): one line per value at the same pos/layer, and each line ends where the next starts.
  - The terminal cursor line has a second override block with its own `\alpha` and `\t` blink, so exits use `\fad`, not `\t(\alpha)`.
- Pop-ons: many `tx` lines have no `\fad`. Overshoot pops use 115 % (worry blocks), 118 % (chips), 104 % (bubble) and `RS._pop` at 70 %.
- **Easing trick:** set `\org(x-20000,y)` and animate `\frz`. That gives an almost pure vertical shift, dy ≈ R·θ, with horizontal drift under 0.1 px and a tilt of at most 0.17° only while moving.
  - `\t(0,d,0.5,\frz0)` is an ease-out; `\t(T-out,T,2,\frz+θ)` is an ease-in exit.
  - `\pos` stays at the rest position, so the band tests still work.
  - Fallback `_EASE="move"`: the entrance becomes `\move(x,y+dy,x,y,0,d)` and the exit is fade only.
- **Blur:** blur in place on the [bg] chain with `gblur@sb` and timeline `enable`, driving the sigma ramp with `sendcmd`.
  - Outside the windows it is a pass-through and costs nothing.
  - The split + trim + overlay alternative is rejected: overlay framesync queues frames in RAM, which is too much for the CT.

## Goal 1: graphics in/out (`shorts_scenes.py`)
```python
@dataclass(frozen=True)
class Motion: in_ms:int; out_ms:int; stagger_ms:int; slide_px:float; rise_px:float  # rise = round(0.4*slide)
def motion_cfg(cfg) -> Motion | None      # None unless cfg.get("shorts_v2.motion", False) is True; clamp in 150-800, out 150-600, stagger 0-150, slide 0-120
def animate(lines: list[str], s: float, e: float, m: Motion) -> list[str]   # pure, never raises (on error returns lines unchanged)
def scrim(s, e, W, H, opacity=0.6, fade: tuple[int,int] | None = None)   # None = today's output byte-identical
def worry_meter(wm, s, e, th, W=1080, motion=False)
def blur_windows(scenes, worry) -> list[tuple[float, float]]   # sorted, merged (s,e) of every built item
```
The missing-key default is False, so bare test configs stay static. DEFAULTS sets `motion: true`.

**`animate`, in order** (times in centiseconds from the parsed line):
1. **Parse** `^Dialogue: (\d+),([^,]+),([^,]+),Default,,0,0,0,,\{([^{}]*)\}(.*)$`. A line that doesn't match passes through.
   - Get the anchor (`\pos`, or `\move` x2,y2), `\an`, has_clip and the drawing bbox.
2. **Chains:** same (layer, anchor, an), sorted by start, where `prev.end == cur.start`.
   - First member: fade-in only. Last member: exit. Middle members untouched. No `\frz` and no delay for chain members.
3. **Stagger:** group the non-chain lines by start cs.
   - Rank 0: `\p1` drawings with area ≥ 120 000 px² (panels).
   - Everything else gets a dense rank by `int(y_rest // 48)` (+1 if the group has a panel).
   - `delay = min(rank*stagger, 4*stagger, max(0, dur - in - out - 0.05))`. Shift the start only, since inner times are line-relative.
4. **Entrance** (non-chain):
   - Plain `\pos`: dy = slide_px.
   - `\move` with x1 == x2 and y1 > y2: rewrite to `\pos(x2,y2)` with dy = y1 - y2 and d = max(in, t2 - t1).
   - Any other `\move`, or any clip line: no slide.
   - Insert after the anchor: `\org(x-20000,y)\frz-{deg(dy)}\t(0,{in},0.5,\frz0)`.
5. **Fade:** remove any existing `\fad(...)` in the first block and insert a single `\fad(fin,fout)`.
   - fin = round(0.8·in), or the existing fade-in for chain heads.
   - fout = out if the line ends at `e`, else 0.
6. **Exit** (line end == e): `\t(T-out,T,2,\frz{deg(rise)})`, adding `\org` if it is missing.
   - Clip lines also get `\t(T-out,T,2,\clip(x0,y0-rise,x1,y1))`.
7. **Tame pops:**
   - `\fscxV\fscyV\t(0,ms,\fscx100\fscy100)` with V < 100 becomes `\fscx{max(V,88)}…\t(0,{max(ms,300)},0.5,\fscx100\fscy100)`.
   - Overshoot pairs `\t(0,a,\fscx1NN\fscy1NN)\t(a,b,\fscx100\fscy100)` become `\fscx88\fscy88\t(0,max(b,300),0.5,\fscx100\fscy100)`.
   - No scale ever goes above 100.

`deg(px) = px/20000*57.29578`, formatted with `.5f`.

Example (DO THIS card, start s+1.2, T = 4600):
```
before {\an7\pos(90,990)\bord0\shad0\1c&H1E3A14&\1a&H00&\fad(200,0)\p1}m ...
after  {\an7\pos(90,990)\org(-19910,990)\frz-0.17189\t(0,350,0.5,\frz0)\t(4300,4600,2,\frz0.06875)\bord0\shad0\1c&H1E3A14&\1a&H00&\fad(280,300)\p1}m ...
```
Scrim with motion:
`{\an7\pos(0,0)\bord0\shad0\1c&H0B0705&\1a&HFF&\t(0,350,0.5,\1a&H66&)\t(T-300,T,2,\1a&HFF&)\p1}m 0 210 ...`

**Worry meter with `motion=True`:**
- Lit blocks fill bottom to top: `\clip(x,690,x+140,690)\t(0,300,0.5,\clip(x,540,x+140,690))`, with the 0.15 s stagger. Unlit blocks fade.
- `N/5` becomes a chain `1/5..N/5` timed to each block's start; the last frame lasts until `e`.
- The panel, title, label and DO THIS card go through the generic pass.

**`events()` wiring:**
- `m = motion_cfg(cfg)`
- `body = animate(fn(...), s, e, m) if m else fn(...)`
- `scrim(..., fade=(m.in_ms, m.out_ms) if m else None)`
- `worry_meter(..., motion=bool(m))`

**Title in `captions.build_ass`** (motion only): segments that touch a hide window get `\fad(250,0)` or `\fad(0,250)` on that edge.

## Goal 2: blur behind scenes (`render.py`)
`render(..., blur_windows: list[tuple[float,float]] | None = None)`. Sigma and ramp come from cfg `shorts_v2.blur_sigma` and `blur_ramp_s`. Blur is applied only with clips and windows; the no-b-roll path ignores it.
```
[bg]sendcmd=c='3.000 gblur@sb sigma 0.30;3.033 gblur@sb sigma 4.43;…;7.483 gblur@sb sigma 0.30',
    gblur@sb=sigma=0.3:steps=1:enable='between(t,3.000,7.500)+between(t,20.000,26.000)'[bgb]
```
- `base = "bgb" if windows else "bg"`. With no windows the argv is identical to today.
- **Ramp-in:** n = ceil(ramp·fps). For k = 0..n, at t = s + k/fps, sigma = max(0.3, σ·(k/n)^0.5).
- **Ramp-out:** at t = e - ramp + k/fps, sigma = max(0.3, σ·(1-(k/n)²)).
- Times use 3 decimals. Windows are clamped to [0, total], merged, and capped at 6.
- **Budget:** ≤ +25 % wall time.
- **Pipeline fallback:** a RuntimeError with blur on triggers one retry without `blur_windows`, before the no-b-roll retry.

## Goal 3: config
Add to `shorts_v2`:
```
motion: true, ease_in_ms: 350, ease_out_ms: 300, stagger_ms: 70, slide_px: 60,
blur_behind: true, blur_sigma: 14, blur_ramp_s: 0.35
```
`motion: false` gives today's v2 bytes. `blur_behind: false` (or `motion: false`) means no blur.

## Goal 4: preview (`scripts/test_shorts_v2.py`)
- **`--preview`** writes `preview.mp4` from the scam clip [2.5, 8.5] and the meter clip [19.5, 26.5], 13 s at 720×1280:
  `-filter_complex "[0:v]trim=2.5:8.5,setpts=PTS-STARTPTS[a];[0:v]trim=19.5:26.5,setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1,scale=720:1280[v]" -map [v] -an -c:v libx264 -preset veryfast -crf 26 -movflags +faststart`
- **`--no-motion` / `--no-blur`** for A/B comparison.
- Pass `blur_windows=shorts_scenes.blur_windows(SCENES, WORRY)` to render.
- Write `m_<scene>_<tag>.png` frames at s+0.1, s+0.25, s+0.5, e-0.2 and e-0.05 for scam (3.0/7.5) and the meter (20/26).

## Tasks
- **T0 [haiku]**, first: copy `tests/fixtures/shorts_v2/*.ass` to `tests/fixtures/shorts_v2_static/`.
- **T1 [haiku]:** `config.py`, `config.example.yaml`, `tests/test_config_parity.py` (+8 keys), README.
- **T2 [sonnet]:** `shorts_scenes.py` and `tests/test_shorts_motion.py`.
  - Start with a libass probe of `\org` + `\frz` (sign, smoothness, nothing disappears); fall back to `_EASE="move"` if it fails.
  - AC: motion off gives `events()` identical to today.
  - AC: one `\fad` per line; lines ending at `e` have fout = out and an exit `\t` ending at T.
  - AC: chain middles have no `\frz`/`\fad`; clip lines have no entrance `\frz`.
  - AC: starts are non-decreasing by rank, panels first.
  - AC: no `\fscx` above 100.
  - AC: lines stay in [s, e] and in the band.
  - AC: the scrim fade matches.
- **T3 [sonnet]:** `render.py` and a `RenderBlur` class in `tests/test_shorts_v2_render.py`.
  - AC: None/[] windows give identical argv, with and without cuts.
  - AC: with windows, one `gblur@sb`, one `between` per window, ascending commands, and `[bgb]` feeds the watermark/ass.
  - AC: the no-b-roll argv is unchanged.
  - AC: a real render succeeds and the mid-window frame differs.
- **T4 [haiku]**, after T2: `tests/test_shorts_motion_matrix.py` (6 scene types + meter), plus a `motion:false` golden case equal to `shorts_v2_static/`.
- **T5 [sonnet, wave 2]:** `pipeline.py` (blur_windows only with v2 + motion + blur_behind + clips; blur-less retry), `captions.py` (Title edge fades, motion only), `tests/test_shorts_v2_pipeline.py`.
- **T6 [haiku, wave 2]:** the `scripts/test_shorts_v2.py` flags.
- **T7 [sonnet, wave 3]:** regenerate only the v2 goldens, run the full suite and pyflakes, do the render-time A/B (blur ≤ 1.25×), then the Opus look-over.

## Tests
```
python -m pytest -q tests/test_config_parity.py tests/test_shorts_scenes.py tests/test_shorts_motion.py tests/test_shorts_motion_matrix.py tests/test_shorts_v2_ass_golden.py tests/test_shorts_v2_render.py tests/test_shorts_v2_pipeline.py
python -m pytest -q tests/test_shorts_ass_golden.py tests/test_growth_render_golden.py tests/test_sound_regression.py tests/test_recap_classic_golden.py tests/test_recap_scenes.py
python -m pytest -q && python -m pyflakes cybershorts
time python scripts/test_shorts_v2.py --out /tmp/sv2m --preview
time python scripts/test_shorts_v2.py --out /tmp/sv2nb --no-blur
```

## Visual check
| Frame | What to see |
|---|---|
| s+0.10 | Scrim about 45 %, panel about 30 px low and partly transparent, footage softening |
| s+0.25 | Panel nearly settled, title in, body fading up |
| s+0.50 | Everything at rest and sharp, blur at full |
| e-0.20 | Elements rising about 8–10 px and fading, blur easing off |
| e-0.05 | Nearly gone, footage nearly sharp; nothing pops off |

Meter: blocks fill bottom to top in order, N/5 counts up, and the DO THIS card slides up after its panel.
