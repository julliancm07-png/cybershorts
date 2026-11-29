# cybershorts — Growth v1 plan (consumer stories, promise, numbered series, CTAs, hook text)

## 1. Findings (where each change hooks in)
- `writer.pick_story` prompt asks for what's "most significant and actionable for IT pros"; `write_script` system prompt is "a sharp friend who works in IT" → main cause of technical skew. `news.fetch_candidates` only filters age/used, newest first; no scoring.
- Don't score inside `fetch_candidates` (`breaking._pick_and_draft` also calls it). New `news.rank_candidates`, called only from `pipeline.make_draft`. Model on `breaking.score_items`: one batched call, `_parse_scores`-style tolerant parse, per-URL db cache, warn-and-continue on failure.
- Hook card today: `captions.build_ass` draws a "Hook" event (style ×1.15 = 105 px, y 0.36h, 0→`hook_seconds`) showing `on_screen_title`; Title event (MarginV 260) starts at `hook_end`. Badge pill sits above the hook via hook line count (`_badge_events`, min top 0.08h). `overlay_times` drives ASS and `sound.short_events` → timing changes go through `overlay_times`.
- End card today: fixed `FOLLOW\N@handle`, only when `dur - beats[-1] <= 4.5`. An 80-char CTA (~5 s + PAD) would fail → when a CTA is passed, threshold from config.
- Sign-off: `validate_script` forces `channel.sign_off`; many tests pin it. Leave `validate_script` unchanged; apply CTA afterwards in `write_script`. `fact_check` ignores configured sign-off → pass the actual CTA.
- Series: `_series_options` applies per-week caps; `validate_script` sets series + hashtag first; `_overlay_kwargs` picks badge (breaking wins). No episode numbering.
- Episode numbers atomic in db: `attach_voice` (record mode, bot.py) runs WITHOUT `draft_lock` → concurrent renders possible; new draft rows start `rendered`/`awaiting_voice`.
- Metadata: `publish` uploads stored `data["youtube_title"]`/`["description"]`; `tiktok_caption(data)` has no cfg (first description sentence) → composed strings frozen into `data` at render time.
- Goldens: `test_shorts_ass_golden` calls `build_ass` with DEFAULTS; `test_sound_regression` runs `render_draft` on `BASE_DATA` (no new fields). RULE: render-time overlays/metadata come only from draft-data fields written at creation, and config switches are re-checked at render. No new `Style:` lines; new text uses inline `\fs`/`\c`/`\alpha` on existing Hook/Caption styles. Old goldens byte-identical with features ON or OFF. Defaults-on changes may NOT touch old goldens; old fixtures never regenerated; new features covered by new golden files only.
- Non-golden tests broken by a default-on feature: turn that feature off in the test setUp (e.g. `news.audience: pro`, `channel.cta: false`); don't edit assertions; list each in the report.

## 2. Data/DB (`db.migrate`, idempotent)
- `GROWTH_DRAFT_COLUMNS = {episode INTEGER, consumer_score INTEGER}` in the same ALTER loop with duplicate-column guard; add to `DRAFT_FIELDS`.
- SCHEMA: `CREATE TABLE IF NOT EXISTS relevance(url TEXT PRIMARY KEY, score INTEGER, who TEXT, big INTEGER, version TEXT, scored_at TEXT)`.
- In migrate after columns: `CREATE INDEX IF NOT EXISTS idx_drafts_series ON drafts(series, id)`.
- `get_relevance(conn, url, version) -> dict|None` (only if version matches); `set_relevance(conn, url, score, who, big, version)`; `assign_episode(conn, draft_id, series) -> int` inside `BEGIN IMMEDIATE`: n = max(MAX(episode), legacy) + 1 over same-series drafts with `id < draft_id`, status NOT IN ('rejected','failed'), kind != 'recap'; legacy = count of such with episode IS NULL; write episode; return n. Only earlier drafts count → re-render never moves a draft past later ones; rejection lets later drafts fill the gap on re-render; a published number is never reissued.
- kv: `last_cta`.

## 3. Prompts
- Relevance call `news.score_relevance` (model `news.relevance_model` → `llm.model`, temp 0): 0–10 "does a regular person (phone, email, bank, shopping, social, home Wi-Fi) need to know or do something?"; 9–10 act now (update phone/browser/router, public scam, consumer breach); 0–2 enterprise/IT only (servers, VPN gateways, dev tools), research, funding. `who` ≤5 words. `big` true only if actively exploited AND very widely used. Reply `[{"score":7,"who":"Android users","big":false}, ...]`; bare int array accepted. `RELEVANCE_VERSION = "1"`.
- `pick_story` (audience ≠ pro): editor "for regular people"; lines `i. [source] [relevance 8/10 · affects: iPhone users] title`; prefer higher relevance unless it repeats a recent topic. `pro` → current prompt unchanged.
- `write_script` with `llm.consumer_angle` (audience ≠ pro): viewer "a regular person, not an IT pro"; beats: (1) who this affects / should you worry; (2) what happened in plain words, define unavoidable terms in <6 words; (3) why it matters to them; (4) ONE concrete action today (or who must act / what to watch); (5) CTA as its own last paragraph. "If it mainly hits businesses, say so; never invent a consumer impact." Optional `Likely affected (hint, not a fact): {affects}`. Facts/TTS/style rules unchanged verbatim; `ending with exactly "{sign_off}"` → `ending with your "cta" as its own final paragraph`.
- New JSON keys (only when feature on): `"hook_text"` ≤7 words big on-screen text, same facts, no hashtags/emoji/URLs; `"cta"` one sentence ≤80 chars containing "follow", tied to the topic, no URLs/#/@, e.g. "Follow so you hear about the next one before your bank texts you."; prompt adds `Do not reuse: "{last_cta}"`.
- `fact_check`: add `hook_text: ...` to claims; ignore `data["cta"]` (fallback sign_off) as the sign-off.

## 4. Config (DEFAULTS == example YAML; GROWTH_KEYS in test_config_parity)
```yaml
channel:   # existing name/handle/sign_off kept; sign_off = last-resort CTA
  promise: "Cyber news that actually affects you, in under a minute."   # "" = off everywhere
  promise_in_metadata: true
  promise_on_end_card: true
  cta: true
  cta_max_chars: 80
  ctas:
    - "Follow so you hear about the next one before your bank texts you."
    - "Follow so the next scam doesn't catch you off guard."
    - "Follow for the cyber news that actually hits your phone."
    - "Follow and you'll know what to update before it matters."
    - "Follow so you're never the last to hear about a breach."
news:
  audience: consumer            # consumer | mixed | pro (pro = old behaviour, no relevance call)
  consumer_weight: 0.7          # mixed uses half
  relevance_model: ""
  pick_pool: 8
  min_consumer_score: 3         # consumer only; ignored if it would leave nothing
  big_story_floor: 7
llm:
  consumer_angle: true
captions:
  hook_text: true
  hook_text_seconds: 2.5
  hook_text_max_words: 7
branding:
  end_card_cta_max_seconds: 7.0
series:
  episodes: true
  badge_format: "{badge} #{n}"
  title_format: "{title} | {series} #{n}"
  caption_format: "{series} #{n}"
  default: {enabled: true, name: "Daily Cyber Brief", hashtag: DailyCyberBrief, badge: "DAILY CYBER BRIEF", breaking: false}
analytics:
  subscribers: true
```

## 5. Architecture
- news.py: `score_relevance(cfg, conn, items) -> None` (sets `consumer_score` int|None, `affects`, `big`; cached; nothing cached on parse failure). `rank_candidates(cfg, conn, candidates) -> list[dict]`: eff = max(score, floor) if big else score (unknown = 5); fresh = max(0, 1 - age_h/max_age_hours) (unknown age 0.5); rank = w·eff/10 + (1-w)·fresh; stable sort; `pro` returns input order.
- writer.py: `pick_story(cfg, candidates, recent_titles, *, audience=None)`; `validate_script(data, story, cfg, series_options=None, default_series=None)` (no option match → default_series as series_opt); `write_script(cfg, story, *, series_options=None, breaking=False, default_series=None, last_cta=None)` → `_growth_fields(cfg, raw, out, last_cta)` after validation; helpers `clean_hook_text(raw, max_words)`, `clean_cta(raw, max_chars)`, `choose_cta(cfg, raw, last_cta)` (valid LLM CTA not equal to last (case/punct-insensitive) else next in `ctas` after last skipping last; empty list → sign_off), `apply_cta(text, cta, sign_off)` (replace last paragraph if it contains "follow" or matches sign_off, else append). Apply to script and voice_script. New keys `hook_text`, `cta`.
- captions.py: `overlay_times(..., hook_text=None, cta=None)` (hook_text → hook_end = hook_text_seconds, badge_end ≥ hook_end; cta → end-card tail limit = end_card_cta_max_seconds). `build_ass`/`write_ass` kw-only `hook_text=None, cta=None, promise=None`. `_hook_layout(w, h, text, size) -> (fs, lines, cy)`: fs from size×1.15 down to ≥ size×0.75 until ≤3 lines; explicit `\N`; max width w−220; badge above hook block, top ≥ 0.08h (else hook moves down); hook bottom ≥120 px above caption top. Badge measures `hook_text or title`; badge font shrinks only if pill > 0.9w. CTA end card: CTA sentence ("follow" in accent), handle, promise at 0.66h fs size×0.4 `\alpha&H40&` wrapped.
- sound.py: `short_events(..., hook_text=None, cta=None)`; `short_sfx` reads `ov.get("hook_text")`, `ov.get("cta")`.
- growth.py (new): `series_item(cfg, name)`, `default_series(cfg, breaking)`, `badge_text(cfg, item, n)`, `episode_label(cfg, series, n)`, `fit_title(cfg, base, label)` (≤100 UTF-16 units incl ` #Shorts`; truncate body with "…"; drop label if it can't fit), `compose_description(cfg, base, label)` (promise, label, base), `compose_tiktok_caption(cfg, data)` (promise, `label: first sentence`, tags), `apply_episode(cfg, conn, draft_id, data) -> dict` (no-op unless data has `youtube_title_base`).
- pipeline.py: `make_draft`: rank_candidates → pick_story on top `pick_pool`; carry consumer_score/affects on story. `make_draft_for_story`: read kv last_cta; pass default_series, last_cta; store consumer_score, affects, promise, youtube_title_base, description_base (base fields only when episodes or promise_in_metadata); after create_draft kv_set last_cta and update_draft(consumer_score). `render_draft`: growth.apply_episode before write_ass, persist data_json. `_overlay_kwargs`: numbered badge, hook_text, cta, promise (each gated, only when present). `_telegram_caption` header: `📺 label`, `👥 affects · n/10`, `🪧 hook_text`, `📣 cta`. `tiktok_caption(data)` returns `data["tiktok_caption"]` if present. `publish`: warning line if a fresh episode calc differs from the video's number.
- analytics.py/youtube.py: `_describe` + consumer_score, series, episode; `build_prompt` lines `consumer=… | ep=… | subs=…`; `build_report` "By series" (avg views, subs per 1k views) and "Consumer ≥7 vs <7"; `analytics_stats` 5th metric subscribersGained, parsed only when len(row) > 4.

## 6. Tasks
Wave 1
- T1 [sonnet] db.py, news.py, tests/test_growth_news.py. AC: migration idempotent on v2/v3 DBs; all assign_episode edge cases; relevance cache → zero LLM calls on re-run.
- T2 [sonnet] writer.py, tests/test_growth_writer.py. AC: new keys/prompts gated; CTA validation + rotation; script and voice_script end with same CTA; old validate_script tests untouched.
- T3 [sonnet] captions.py, sound.py, tests/test_growth_captions.py, new fixtures shorts_ass/growth_full.ass + growth_hook_only.ass. AC: old goldens byte-identical; new goldens + geometry tests; SFX aligned with overlay_times.
- T4 [haiku] config.py, config.example.yaml, tests/test_config_parity.py (GROWTH_KEYS), README.md (v4 section: switches + suggested bios, TikTok 71 chars "Cyber news that actually affects you, in under a minute. New one daily."; YouTube: promise + series list + "New Shorts daily, recap every Sunday."). AC: parity passes.
Wave 2
- T5 [sonnet] growth.py, pipeline.py, tests/test_growth_pipeline.py, tests/test_growth_render_golden.py (own runner reusing `_fake_run`; new golden ffmpeg_golden/growth_series.json). AC: e2e mocked draft shows numbered badge/title/caption/description; test_sound_regression passes features on and off.
- T6 [sonnet] analytics.py, youtube.py, tests/test_growth_analytics.py. AC: report/prompt include consumer_score, series/episode, subs; 4-column response still parses.
- T7 [haiku] scripts/test_growth_render.py. AC: renders one Short offline, saves frame_0.5.png, frame_1.5.png, frame_end.png (beats[-1]+0.6 s), 1080×1920, to --out (default ./growth_frames).
Wave 3: Sonnet full suite + fixes; Opus final review incl. PNG frames.

## 7. Tests (offline, writer.chat mocked)
- Goldens: old ASS/ffmpeg fixtures never regenerated; test running old cases with all growth switches on and all off → identical; new goldens cover features.
- Titles: 100-unit limit with 🚨 prefix, emoji = 2 units, long series name, existing #Shorts, label dropped when it can't fit.
- Episodes: first #1; 3 legacy → #4; A pending → B #5; A rejected then B re-render → #4; B published #5 then A rejected → C #6; failed/recap excluded; per-series counting; re-render A never changes; two threads on a file db differ; episodes false → unchanged.
- CTA: too long / no "follow" / URL/#/@ / equals last → fallback; 6 drafts never repeat consecutively; empty list → sign_off; end-card text equals spoken last paragraph; fact_check receives the CTA.
- Relevance: partial cache → only uncached sent; parse failure caches nothing, freshness order; version bump rescores; pro no call, original order; big floor; min_consumer_score fallback.
- Geometry: badge bottom < hook top; hook bottom < caption top − 120; badge top ≥ 0.08h; hook x in [110, w−110]; promise y ≤ 0.72h.
