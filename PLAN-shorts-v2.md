# cybershorts — Shorts v2 plan (motion scenes, Worry Meter, faster cuts)

Baseline about 1590 tests (`python -m pytest -q`). Visual spec: `design/shorts-v2/mock.py` and the PNGs in that folder. Reuse their geometry and colours.

## Findings
- **Caption position.** `captions.build_ass` centres captions at `int(h*0.6)` = **1152** (font 92, Alignment 5), which is inside the scene band (280–1300). The persistent `Title` event (an8, MarginV 260, `hook_end` to end card) overlaps scene tops. Watermark (y 36–186) and Handle (about y 1730–1770) are fine.
  - Fix: when scenes or the meter exist, captions go to `caption_y`×h (default 0.77, about 1478). The `Title` event is split so it is hidden while a scene or meter is on screen. `_hook_layout` is unchanged.
- **CVE card.** The data card sits in beat 2, at `ot["card"]` = (beats[1], min(+4.5 s, beats[2])). With v2, a scheduled `cve` scene replaces it: drop `card` from the build_ass kwargs and reuse the window. The SFX overlay keeps `card`.
- **Default style.** Recap builders (`ev/rr/tx`) emit `Style Default`, which the build_ass header lacks. Add the mock's `Style: Default` line only when v2 is active.
  - Builder lines have no trailing `\n`; append one.
  - WrapStyle 0 is fine because `fit_text` keeps lines under 900 px. A test asserts this.
- **Beats.** The script has 4–5 paragraphs: hook, what happened, why it matters, action, CTA. `beat_times` gives paragraph starts, and the end card starts at `beats[-1]`.
  - Body beats are 1..len−2, and the meter goes on beat len−2.
  - Scenes only go in paragraphs 2..N−2, so `swap_hook` never breaks a cue.
- **Golden risk.** `test_sound_regression` uses `config.load()` defaults. So every render-time v2 effect is gated on the draft carrying `data["shorts_v2"]`; golden `BASE_DATA` lacks it, so the goldens stay identical.
- **Reused validators.** `recap_visuals._SCENE_FNS`, `_Ctx.text`, `_PHONE_RE`, `_fit`, `_clean_str`, `story_word_ranges`, `cue_time`. Add the public alias `SCENE_VALIDATORS = _SCENE_FNS`.
- **Reused builders.** `recap_scenes.stat/terminal/cve/headline` work in any `Box`. Only `scam` and `flow` need vertical versions.
- **SFX.** `sound.short_events` already has a `"card"` kit SFX (priority 2) plus `_select(min_gap)`. Scene entries reuse it.
- **LLM timeout.** `writer.chat` hard-codes `timeout=90`. Add a `timeout: float = 90` kwarg.

## LLM call: `shorts_visuals.write_shorts_visuals(cfg, story, data) -> dict | None`
- **Input:** source = title + summary + article + `recap_visuals._card_text(card)`; script numbered `[P1]..[Pn]`. Cues only from P2..P(n−1).
- **Model:** `shorts_v2.model` or `llm.model`, temperature 0.4, `timeout=shorts_v2.timeout_seconds`. Retry once on a parse ValueError; any exception returns None.
- **JSON returned:**
```
{"worry": {"level": 1-5, "label": "<=40 chars why", "action": "<=70 chars, ONE concrete action, no links/phone numbers/sites"},
 "scenes": [ {"type": "scam|stat|flow|terminal|headline", "para": 2..n-1, "cue": "3-8 consecutive words from that paragraph", ...fields} ] (0-3)}
```
- **Fields:** same as recap, plus `headline` `{"text": <=48}`. Scam: `flags` up to 3, each ≤14 chars; `body` ≤110, with `{link}`.
- **Stored:** `data["shorts_v2"] = {"v": 1, "worry": {...}?, "scenes": [...], "dropped": [...]}`, only if a valid worry or a scene survives. It is cached, so `/redo` and re-renders never call the LLM again.

### Validation (pure, never raises)
- `parse(raw)`: `writer.extract_json`; raises ValueError when neither `worry` nor `scenes` is present.
- `clean(raw, source, script, cfg)`:
  - type must be in `shorts_v2.scenes` and not `cve`;
  - `para` must be an int in 2..n−1; the cue is cut to 8 words;
  - `SCENE_VALIDATORS[type]` checks the body; `headline` uses `ctx.text(text, 48)`;
  - scam flags `_fit(…,14)`, so anything over 21 chars is dropped; body `_fit(…,110)`;
  - keep at most 4.
- `clean_worry(raw, ctx)`:
  - level: a bool is rejected; int, float or digit-string becomes `int(round())` clamped to 1..5; anything else returns None.
  - label: `ctx.text(label, 40)`, else `""`.
  - action: `_fit(…,70)`, then `""` if `host_ioc`, `_PHONE_RE` or `facts_ok` fails. In that case the DO THIS card is omitted.

## Timing: `shorts_scenes.schedule(cfg, v2, *, words, script, beats, duration, ot, card=None) -> {"scenes", "worry", "cuts"}` (pure)
- **Body beats:** 1..len−2; window_i = [beats[i], beats[i+1]]. Fewer than 3 beats means nothing is scheduled.
- **Blocked windows:**
  - hook: [0, max(hook_end, badge_end) + 0.3];
  - end card: [ot.end_card or beats[−1], dur];
  - card: ot.card, unless it is converted to a cve scene.
- **Meter (first):** beat len−2; s = beats[i]+0.15; e = min(beats[i+1]−0.05, s+`worry_max_s`). It needs ≥ `worry_min_s` and must not start in a blocked window.
- **CVE:** auto when `cve` is allowed and a card is confirmed. Window = ot.card extended to ≥ `min_scene_s` inside beat 2; it replaces the card overlay.
- **LLM scenes:**
  1. Anchor via `cue_time`, falling back to `beats[para−1]+0.4`.
  2. Length by type: scam 4.5, flow 4.5, cve 4.0, terminal 4.0, stat 3.0, headline 2.5, clamped to [`min_scene_s`, `max_scene_s`].
  3. s = max(t−0.15, window start); e = min(s+len, window end). Shift back if needed, otherwise drop.
- **Reject a scene that:** overlaps a blocked window, is less than `footage_gap_s` from another item, pushes coverage over `max_cover`×dur, or is beyond `scenes_max` (the meter is excluded from that count).
- **Cuts:** beat segments longer than `cut_max_s` are split into equal parts. Scene starts are added as cuts when at least 1.0 s from others. The result is sorted; [] when `punch_in` is false.

## Files, owners, signatures
- **`shorts_visuals.py`** (new, T2): `SCENE_TYPES`, `source_text`, `prompt`, `parse`, `clean`, `clean_worry`, `write_shorts_visuals`.
- **`recap_visuals.py`** (T2): alias `SCENE_VALIDATORS = _SCENE_FNS`.
- **`writer.py`** (T2): `chat(..., timeout: float = 90)`.
- **`shorts_scenes.py`** (new, T3). Functions return `list[str]` with no newlines:
  - `scrim(s,e,W,H,opacity)`;
  - `vscam` (mock geometry; chip font 40→28 until the row fits 960 px, else drop the last flag);
  - `vflow` (2–4 stacked nodes 760×150, red down-arrows, optional "Fixed in" pill);
  - `BOXES`, all ending at y ≤ 1300;
  - `VBUILDERS`;
  - `worry_meter(wm,s,e,th,W=1080)`, a copy of the mock: level colour, 0.15 s stagger, DO THIS card using `fit_text(action,780,50,min_size=38,max_lines=2)`;
  - `events(scenes,worry,cfg,W,H)`;
  - `schedule(...)`.
- **`captions.py`** (T3): `build_ass(..., scenes=None, worry=None)` and the `write_ass` pass-through. With both None the output is byte-identical. Otherwise: add the Default style, move captions to `caption_y`, split the Title, and append the events (lazy import).
- **`render.py`** (T4): `render(..., cuts=None, punch_scale=1.0)`. With `cuts=None` the code path is unchanged. With cuts, each beat segment gets `split=k`, and each sub-part gets its own trim and setpts, with zoom alternating 1.12 and 1.12×punch_scale in alternating Ken Burns directions, then concat into `[bg]`.
- **`sound.py`** (T4): `short_events(..., scene_starts=None)` adds `(t,"card")` when `shorts_v2.scene_sfx` is on. `short_sfx` reads `ov.get("scene_starts")`.
- **`pipeline.py`** (T5):
  - `make_draft_for_story` calls `write_shorts_visuals` after `_confirmed_card`, in a try/except, only when enabled, for regular and breaking drafts.
  - `render_draft` schedules, then passes the scenes and worry to the ASS and drops `card` when a cve scene is scheduled. It passes `scene_starts` to sound and cuts/punch_scale to render; the no-b-roll retry passes no cuts. Any failure falls back to a plain render.
  - Header line: `🎚 Worry N/5 · 🎬 scam, stat`.
- **Config** (T1): `config.py` DEFAULTS, `config.example.yaml`, the parity test `SHORTS_V2_KEYS`, and README.
```
shorts_v2: {enabled: true, model: "", timeout_seconds: 45,
  scenes: [scam, stat, flow, cve, terminal, headline], scenes_max: 3,
  min_scene_s: 2.5, max_scene_s: 4.5, footage_gap_s: 1.5, max_cover: 0.5,
  worry_meter: true, worry_min_s: 3.5, worry_max_s: 6.0, scrim_opacity: 0.6,
  caption_y: 0.77, punch_in: true, punch_scale: 1.08, cut_max_s: 3.0, scene_sfx: true}
```

## Tasks
- **T1 [haiku]** Config, docs, fixture `tests/fixtures/shorts_v2_llm.json`. AC: parity passes; an empty config loads all keys.
- **T2 [sonnet]** Visuals and its tests. AC: the fixture matrix drops exactly the bad items; level clamps; a bad action becomes `""`; chat failure returns None; recap tests are green.
- **T3 [sonnet]** Scenes, captions, scenes tests, and a new ASS golden (`REGEN_SHORTS_V2_GOLDEN=1`). AC: one test per schedule rule; events within [s,e] and y 280–1300; None output is identical; no caption y < 1340 when v2 is on.
- **T4 [sonnet]** Render, sound, render tests. AC: `cuts=None` argv is identical; cuts produce split, per-cut trim and alternating scale; `scene_starts` None leaves output unchanged.
- **T7 [haiku]** `scripts/test_shorts_v2.py` smoke render. AC: runs offline and writes PNGs.
- **T5 [sonnet, wave 2]** Pipeline and its tests. AC: fallback works, the cache is reused, the header line appears, breaking drafts work, b-roll off works.
- **T6 [sonnet, wave 3]** Full suite and pyflakes; fix drift without regenerating old goldens.

## Tests
```
python -m pytest -q tests/test_config_parity.py tests/test_shorts_visuals.py tests/test_shorts_scenes.py tests/test_shorts_v2_ass_golden.py tests/test_shorts_v2_render.py tests/test_shorts_v2_pipeline.py
python -m pytest -q tests/test_shorts_ass_golden.py tests/test_growth_render_golden.py tests/test_sound_regression.py tests/test_recap_classic_golden.py
python -m pytest -q
python -m pyflakes cybershorts
```

## Sample render
`python scripts/test_shorts_v2.py --out /tmp/sv2`: 30 s lavfi test clip and sine WAV; scenes scam 3.0–7.5, stat 9.0–12.0, flow 13.5–18.0; worry 20–26 level 3; plus hook, badge and CTA; cuts with punch 1.08. Frames at 1.0, 3.6, 5.2, 10.5, 15.5, 22.5 and 28 s.
