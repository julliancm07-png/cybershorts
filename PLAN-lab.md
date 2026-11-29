# cybershorts — Lab walkthrough videos plan

Baseline 1162 tests. Old Shorts / classic recap / ffmpeg goldens stay byte-identical: every shared-code change is an optional argument whose default keeps today's behaviour.

## 1. Findings
- Restart safety: `/recap` Popen dies on bot restart. Lab uses `cybershorts-lab.path` (`PathExists=/opt/cybershorts/data/lab.request`): `/lab check`/`/lab redo` only create that file; the job deletes it first; if it reappears mid-job systemd re-runs after. No root/polkit.
- Kind filters: only `kind='recap'` is excluded today in `db.recap_candidates`, `db._live_where` (episodes; uses `series IS ?` so NULL-series lab drafts would count), `recap.account_week`, analytics. Add `db.NON_NEWS_KINDS = ("recap","lab","lab_short")` + `db.news_kind_sql(alias)`; use in all four.
- Publish routing: `pipeline.publish` routes only `recap`; `bot.offer_retry`/`offer_stuck` check `== "recap"` → `in ("recap","lab")`.
- `youtube.upload`: privacy and containsSyntheticMedia from global config; lab = real voice → synthetic False. Add optional `privacy=None, synthetic=None, language=None` (all None → body unchanged). No captions.insert helper yet.
- `pipeline._short_error` scrubs a fixed list → add nextcloud_app_password. `alerts.scrub` already iterates SECRET_KEYS.
- Lock: a 20-min recording holds draft_lock ~50 min. Lab job takes it non-blocking (busy → exit 0, next poll retries). Raise cybershorts-draft.service TimeoutStartSec to 100min.
- Silence cutting: trim+concat with ~150 split branches would blow 2 GB → one `select` expr + `setpts=N/30/TB` (video) and `aselect` (audio). Snap cuts to 1/30 s; `asetnsamples=n=1600` (48000/30) so audio frames align with video; ranges as `gte(t,A)*lt(t,B)`.
- Silent screen action: only cut where silence overlaps a `freezedetect` still window (`lab.static_only: true`), one extra decode ~1–3 min.
- OBS auto-remux leaves x.mkv and x.mp4 → group by stem, prefer .mp4, mark other `duplicate`. Ignore names starting `.`/`~`, `*.part`, `.~lock*`, "conflicted copy".
- Nextcloud: ready = same etag+size on two polls AND ≥ `lab.settle_seconds` (300) since last change. After a 401, skip timer polls 6 h (kv `lab_auth_backoff_until`); `/lab check` bypasses. HTTP 400 "untrusted domain" → trusted_domains hint (README).
- requests turns PROPFIND into GET on 302 → `allow_redirects=False`, refuse http:// (never Basic auth in clear), any 3xx → "use https://".
- Preview: 480p@600k makes terminal text unreadable → lab preview 1280x720@15fps sized to 45 MB (~700 kbps); drop to 854x480 if bitrate < 450k (recordings > ~12 min).
- YouTube: end screens can't be set via API → outro keeps text in top 40%; README "set end screen in Studio". Quota ~2,100 units/lab video (upload 1600, caption 400, thumb 50, comment 50) — verify; failure leaves a retryable failed draft.
- Whisper: base.en weak on jargon → `lab.whisper_prompt` as `initial_prompt`.
- Estimates (8 min, 2 cores/2 GB): download 5–40 s; loudnorm+silence+cut ~1 min; freezedetect 1–3 min; whisper base.en int8 2–4 min; LLM 15–40 s; final encode x264 veryfast CRF 20 1080p30 6–12 min; thumb+preview 1–2 min → ≈12–25 min total. 20-min recording ≈35–60 min → service TimeoutStartSec=150min. RAM peak ~0.6 GB. Output 90–250 MB. Disk peak = source + ~0.5 GB; require free ≥ size + `lab.min_free_mb` (2048); `lab.max_mb` 4000.
- OBS README: 1080p, 30 fps, H.264, CQP 22, mkv (or remux to mp4, never both). x264: `-preset veryfast -crf 20 -g 60 -bf 2`, no tune; lanczos downscale; pad odd aspects; fps=30.

## 2. DB (idempotent, db.SCHEMA + migrate)
```sql
CREATE TABLE IF NOT EXISTS lab_files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, fileid TEXT, etag TEXT, size INTEGER, mtime TEXT,
  stable_polls INTEGER DEFAULT 0, changed_at TEXT, status TEXT DEFAULT 'seen', draft_id INTEGER,
  processed_etag TEXT, changed_notified INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, error TEXT,
  first_seen TEXT, last_seen TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_lab_files_status ON lab_files(status, first_seen);
```
- Statuses: seen, ready, processing, done, rejected, failed, gone, duplicate.
- `LAB_DRAFT_COLUMNS = {"yt_caption_id": "TEXT"}` (same ALTER loop, DRAFT_FIELDS).
- Helpers: `lab_file_get(conn, id)`, `lab_file_by_path`, `lab_files(conn, statuses=None)`, `lab_file_insert(conn, **f) -> int`, `lab_file_update(conn, id, **f)` (LAB_FILE_FIELDS allowlist). kv: `lab_ideas_week`, `lab_poll_failures`, `lab_auth_backoff_until`.
- Lab draft row created only after a successful render: `kind='lab'`, `story_url='lab:<lab_id>:<etag[:12]>'`, status rendered. Outputs `videos/draft_{id}.mp4`, `work/draft_{id}_{thumb.jpg,preview.mp4}`, `work/draft_{id}.srt` (existing cleanup globs). In-progress temps `work/lab_{lab_id}_*`, removed in finally + sweep older than keep_days.

## 3. WebDAV client (lab_source.py)
- `base_url(cfg)` https only (else NextcloudError), no trailing slash. `folder_url = base + "/remote.php/dav/files/" + quote(user, safe="") + "/" + quote(folder) + "/"`.
- `effective_verify(cfg)`: `lab.ca_bundle` path if set; else False if `verify_tls` false AND host is RFC1918/loopback/link-local or ends .lan/.home.lan/.local; else True (+warning setting ignored for public host).
- `_session(cfg)`: auth=(user, app_pw), trust_env=False, UA "cybershorts". InsecureRequestWarning silenced only inside `warnings.catch_warnings()` around these calls.
- PROPFIND Depth 1, allow_redirects False, timeout (10, 60), props getetag, getcontentlength, getlastmodified, resourcetype, getcontenttype, oc:fileid; read ≤5 MB. 207 OK; 401 login rejected (check app password); 404 folder not shared / name mismatch; 400 untrusted domain → trusted_domains hint; 3xx use https; SSLError → verify_tls/ca_bundle hint; connection → unreachable. Password never in URLs/logs/exceptions; errors via _short_error.
- `parse_propfind(xml, folder_path) -> list[RemoteFile(name, size, etag, mtime, fileid, content_type)]` (pure, ElementTree): only 200 propstats; skip folder itself and collections; unquote href; reject "/" or ".." in name and ignore patterns; strip etag quotes.
- `download(cfg, rf, dest, *, max_bytes)`: GET stream, timeout (10, 120), 1 MiB chunks to dest.part; abort if > max_bytes, final size mismatch, or ETag header ≠ PROPFIND etag; os.replace. Local name never from remote name.
- `poll(cfg, conn, files, now) -> PollResult(new, ready, changed, gone, duplicates)`: new → insert seen + Telegram "📥 found X, 1.2 GB"; seen/ready unchanged → stable_polls+1, ready when stable_polls ≥ 1 and settle passed; changed → seen, changed_at; done/rejected/failed with etag ≠ processed_etag → notify once "changed since processing, send /lab redo N" (never auto); seen/ready missing → gone.
- `recover_stale(conn)` (processing → ready if attempts < 2 else failed + note), `next_ready(conn)` (oldest), `redo(conn, ref)` (id or "last"; seen, stable_polls=1, attempts=0), `request_check(cfg)`, `free_space_ok(cfg, size)`, `cleanup_work(cfg, days)`, `configured(cfg)` (lab.enabled and all NEXTCLOUD_* set).

## 4. LLM schemas
Ideas (`lab_ideas`, one call, temp 0.7, model lab.model or llm.model): input this week's published Shorts (recap_candidates last 7 days: id, title, first 2 description sentences) + `lab.inventory`.
```
{"ideas":[{"title":"<=70","short_ids":[draft ids],"news_hook":"<=160","lab_angle":"<=200",
  "setup":"<=160","talking_points":["<=90", x5-7],"safety":"<=160","est_minutes":3-8}]}
```
Validation: ≤ lab.ideas.count; <4 points drop, cut to 7; >1.5× cap drop, else truncate; short_ids ⊆ input; safety without own/lab/VM/permission → IDEAS_SAFETY_DEFAULT; lab_safety.scan_text on each idea → ⚠️ lines; ValueError retry once; zero Shorts → note, no call. Timer skips if kv has this ISO week; `/lab ideas` forces.

Metadata (`lab_meta`, one call, temp 0.4): input `[mm:ss] text` per segment (≤40k chars), edited duration, channel name.
```
{"title":"<=100","summary":"2-4 sentences <=600","key_steps":["<=90", 3-6],"tags":[<=15],
 "hashtags":[<=3],"thumbnail_text":"<=4 words","first_comment":"<=300, ends with ?",
 "chapters":[{"start_seconds":int,"title":"<=60"}],"thumbnail_at":seconds,
 "short_span":{"start_seconds":n,"end_seconds":n,"hook":"<=7 words"}}   // only when make_short
```
- Facts: `recap_visuals.facts_ok(text, transcript)` on title, summary, steps, thumbnail text. CVE/version/number/date failure drops the field (title fallback "Lab walkthrough: <clean stem>") + ⚠️; name failure only soft ⚠️ "unverified name X" (whisper misspells tools).
- Strip URLs/emails/public IPs/domains (lab_safety) from every generated field. Tags via recap._clean_tags, thumbnail text via recap._thumb_text, comment via writer._clean_first_comment.
- `clean_chapters(raw, edited_dur)`: int starts in [0, dur−10], sorted, dedup, non-empty titles; first ≤5 → 0; need ≥3 and ≥10 s apart else none + reason. `shift_chapters`: first stays 0, rest + intro_seconds; must pass `recap.valid_chapters(ch, total)`.
- thumbnail_at in [2, edited_dur−1] else 25%.
- Description: summary, "In this video" steps, "Chapters" (recap.format_chapters), fixed SAFETY_LINE (code constant), lab.subscribe_line, hashtags; ≤4900 bytes; no links.
- ValueError retry once; then `fallback_meta` + ⚠️ "metadata failed, edit in Studio".

## 5. Config (DEFAULTS == example YAML; LAB_KEYS in parity test)
```yaml
lab:
  enabled: true            # inert until NEXTCLOUD_URL/USER/APP_PASSWORD are set
  folder: "cybershorts-lab"
  verify_tls: false        # honoured only for private/.lan/.local hosts
  ca_bundle: ""
  extensions: [".mp4", ".mkv", ".mov"]
  settle_seconds: 300
  max_mb: 4000
  min_free_mb: 2048
  max_minutes: 20
  audio_track: 0
  denoise: true
  highpass_hz: 80
  loudness: {i: -16, tp: -1.5, lra: 11}
  trim_silence: true
  max_silence: 1.2
  keep_silence: 0.35
  silence_db: -40
  static_only: true
  whisper_model: ""
  whisper_prompt: "Homelab walkthrough: Proxmox, Kali Linux, nmap, Wireshark, VLAN, OPNsense, Docker, SSH, DNS, AdGuard, Nextcloud, Metasploitable, DVWA."
  language: "en"
  model: ""
  inventory: ""
  allowed_domains: []
  intro_seconds: 3
  outro_seconds: 12
  width: 1920
  height: 1080
  fps: 30
  crf: 20
  preset: veryfast
  render_timeout: 5400
  category_id: "28"
  privacy: public
  captions: true
  caption_name: "English"
  first_comment: true
  subscribe_line: "New cyber news Shorts daily."
  ocr_check: false
  ocr_every_seconds: 5
  make_short: false
  ideas: {enabled: true, count: 3}
  preview: {height: 720, fps: 15, max_mb: 45, min_kbps_720: 450}
  poll_alert_after: 4
```
SECRET_KEYS += NEXTCLOUD_URL, NEXTCLOUD_USER, NEXTCLOUD_APP_PASSWORD; .env.example same three lines.

## 6. Architecture
**lab_edit.py** (argv builders pure; `run_ff(argv, *, timeout, what, cwd=None, stderr=False) -> str`):
`Probe(duration, width, height, fps, vcodec, has_audio, a_index, a_start, v_start)`, `parse_probe(json)`, `probe(path)`; `audio_measure_cmd(cfg, src, p)`, `parse_loudnorm(stderr)`, `audio_clean_cmd(cfg, src, p, measured, out_wav)` (highpass, afftdn=nr=12:nf=-50, loudnorm linear 2nd pass with measured, aresample=48000, mono, atrim/adelay for A/V start offset); `silence_cmd(cfg, wav)`, `parse_silences(stderr, dur)`, `freeze_cmd(cfg, src)`, `parse_freezes(stderr, dur)` (`-loglevel info -nostats`; missing end = EOF); `cut_ranges(silences, dur, *, max_silence, keep, fps, freezes=None) -> [(a,b)]` (kept ranges snapped to 1/fps, empty dropped); `TimeMap(ranges)` with `.old_to_new`, `.new_to_old`, `.duration`, `.removed`; `select_expr(ranges)`; `audio_cut_cmd(cfg, wav, ranges, out_wav)` (asetnsamples, aselect, asetpts=N/SR/TB); `mix_cmd(cfg, main_wav, intro_s, outro_s, out_wav, *, theme, sting, bed)` (intro theme trimmed+fade or silence; outro sting + bed at bed_db+8 with fades or silence; concat a=1 → stereo 48k; kit via sound.kit_file, sound._gain, music.kit_beds, sound.recap dB); `final_cmd(cfg, src, p, ranges, intro_png, intro_ass, outro_png, outro_ass, audio_wav, total, out)` (one encode; intro/outro bg decoded once `-framerate 30 -i png` → loop, trim, ass=; main `[1:v:0]setpts=PTS-STARTPTS,fps=30,select,setpts=N/30/TB,scale lanczos,pad,setsar=1,format=yuv420p`; concat=n=3:v=1:a=0; audio from full.wav; x264 as above; -threads 2, -filter_complex_threads 2, +faststart; tmp then replace).

**lab_captions.py**: `transcribe(cfg, wav) -> [{start, end, text, words}]` (own model cache, cpu_threads=2, int8, word_timestamps, vad_filter, initial_prompt); `build_cues(segments, *, max_chars=42, max_lines=2, max_dur=7.0, min_dur=0.8, offset=0.0)`; `wrap_lines`, `srt_time`, `format_srt(cues)`.

**lab_safety.py** (pure): `scan_text(text, *, allowed_domains=(), kinds=ALL) -> [(kind, redacted)]`, `scan_transcript(segments, cfg) -> [{t, kind, text}]`, `is_public_ip(s)` (ipaddress is_global; RFC1918/CGNAT/Tailscale/doc ranges pass), `is_public_domain(host, allowed)` (recap_visuals._TLDS), `redact(s)` (first 2 chars + "…"; secrets never sent to Telegram), `flag_lines(flags, limit)`, `SCRUB_REMINDER`, `SAFETY_LINE`. Kinds: password (password/passphrase/PIN + is/:/= + token); token ("api key"/token/secret/bearer/"private key" + ≥8 alnum; alerts._TOKENISH; AKIA…, ghp_…, xox?-, JWT, hex ≥32, base64 ≥32); public_ip; domain; email; phone (NANP / ≥10 digits, not IP/version shapes); attack_other (attack verb + not-yours target: neighbour, school, work, public Wi-Fi, "without permission", tool next to public IP/domain; suppressed by "my lab", "my own", "my VM", Metasploitable, DVWA, TryHackMe, Hack The Box).

**lab_meta.py**: `prompt(cfg, transcript, edited_dur, *, want_short)`, `validate_meta(raw, *, transcript, segments, edited_dur, intro_s, total, cfg) -> dict` (never raises; warnings), `clean_chapters`, `shift_chapters`, `build_description(cfg, meta, chapters)`, `fallback_meta`, `write_meta(cfg, segments, edited_dur, *, intro_s, total, name) -> dict`.

**lab_ideas.py**: `week_shorts(cfg, conn, now=None)`, `prompt`, `validate_ideas(raw, shorts)`, `format_ideas(ideas) -> str` (HTML ≤4096), `run(cfg, *, force=False) -> str|None`.

**lab_cards.py** (pure ASS via recap_newsroom._header, recap_scenes theme/rr/tx/fit_text): `intro_ass(cfg, title, channel, handle, seconds)` (2-line title, accent "LAB" pill, channel, fades); `outro_ass(cfg, handle, seconds, line)` ("SUBSCRIBE" pill, handle, line, all y < 0.4H); `thumbnail_ass(cfg, text, *, w=1280, h=720, label="LAB")` (right half, below logo).

**lab_render.py**: `render_cards(cfg, work, prefix, title) -> dict` (one recap_render.render_background + 2 ASS); `render_final(...) -> Path`; `thumb_still_cmd(png, out)` (right 55% boxblur + darken via overlay); `render_thumbnail(cfg, final, at, text, work, out_jpg) -> Path|None` (extract_still → thumb_still_cmd → recap_render.render_thumbnail); `render_preview(cfg, src, out, dur) -> Path` (720p15 or 480p15 via recap_render.preview_bitrate_kbps).

**lab.py**: `poll_once(cfg) -> PollResult`; `process_next(cfg) -> int|None` (caller holds lock): recover_stale → re-PROPFIND confirm etag → ext/size/free disk → download → probe → length (reject > max_minutes / no audio, note) → edit → transcribe (no speech → reject) → safety scan → write_meta → mix audio → cards → final render → `_maybe_ocr`/`_maybe_short` (guarded import, skip on ImportError/off) → thumbnail → SRT → preview → create draft + send_review → file done with processed_etag; finally delete download + temps. Telegram notes: "processing X (8:12, ~20 min)", rejected, failed. `run(cfg, *, on_demand=False) -> int`: not configured → exit 0 info; 401 backoff; unreachable → 0 until poll_alert_after consecutive then 1; lock non-blocking, Busy → 0; one job per run. `status_text(cfg)`, `redo(cfg, ref)`.

**lab_publish.py**: `lab_caption(data, draft_id) -> str` (≤1024: "🧪 Lab walkthrough #id", title, edited duration + cut amount, source-codec warning, chapters, ≤6 ⚠️ then "+N more", 🔎 SCRUB_REMINDER, 🖼 thumbnail text; trim chapters first then flags; scrub line never cut); `send_review(...)` via `recap_publish.send_review(..., caption=lab_caption(...))`, full flag list as follow-up text if cut; `publish(cfg, draft_id) -> str`: upload (category_id, privacy=lab.privacy, synthetic=False, language="en") → save youtube_id; thumbnail retried every time; caption only if no yt_caption_id and youtube.find_caption finds none by our name (skip + note without force-ssl); comment only if no yt_comment_id. Re-publish runs only missing steps; never TikTok.

**Edits**: youtube.py `upload(..., privacy=None, synthetic=None, language=None)`, `upload_caption(cfg, vid, srt, *, language, name) -> (id|None, reason)` (never raises, 1 retry on 5xx), `find_caption(cfg, vid, name) -> str|None`. recap_publish.send_review(..., caption=None). pipeline.py: publish dispatch for lab; cleanup calls lab_source.cleanup_work; _short_error adds Nextcloud secret. recap.account_week + analytics (`d["recap"] = kind in NON_NEWS_KINDS`; report keeps all). bot.py: `/lab [status|ideas|check|redo [id]]`, /start help, lab like recap in offer_retry/offer_stuck. scripts/lab.py: `poll` (default) and `ideas [--force]`, SIGTERM→SystemExit like recap. doctor.py: env set; online PROPFIND (reachable, login OK, N recordings), TLS mode; tesseract if ocr_check; free GB in data/work vs max_mb+min_free_mb. systemd: cybershorts-lab.service (oneshot, TimeoutStartSec=150min, Nice=10, alert hooks), cybershorts-lab.timer (`OnCalendar=*:0/15`, RandomizedDelaySec=60), cybershorts-lab.path, cybershorts-lab-ideas.service/.timer (`Fri *-*-* 17:00:00 America/New_York`, Persistent=true); cybershorts-draft.service TimeoutStartSec=100min.

## 7. Tasks
Wave 0
- T1 [haiku] config.py, config.example.yaml, .env.example, tests/test_config_parity.py (LAB_KEYS, secrets), db.py (table, column, helpers, NON_NEWS_KINDS, news_kind_sql, exclusions in recap_candidates and _live_where), tests/test_db_lab.py. AC: parity; migrate twice on v3 and growth DBs; lab/lab_short excluded from candidates and next_episode.
Wave 1
- T2 [sonnet] lab_source.py, tests/test_lab_source.py, tests/fixtures/lab_propfind/{basic,encoded_names,collections_and_temp,non200}.xml. AC: parse matrix; https enforced; verify gate; 401/404/400/3xx/SSL messages without password; download rejects oversize/short/etag-changed; stability/settle/duplicate/changed/gone state table.
- T3 [sonnet] lab_edit.py, lab_captions.py, tests/test_lab_edit.py, tests/test_lab_captions.py, tests/fixtures/lab_ffmpeg/*.txt. AC: argv snapshots; silence/freeze/loudnorm parsing; cut_ranges snapping + freeze intersection; TimeMap round trip; SRT limits.
- T4 [sonnet] lab_safety.py, lab_meta.py, lab_ideas.py + tests, tests/fixtures/lab_llm_{meta,ideas}.json. AC: safety matrix (each kind ±, RFC1918, CGNAT, .home.lan, "my lab" suppression); chapters valid/invalid/shifted; fact hard/soft split; ideas validation + weekly idempotency.
- T5 [haiku] youtube.py, tests/test_youtube_lab.py. AC: default upload body byte-equal; caption insert/find mocked; missing scope → skip.
Wave 2
- T6 [sonnet] lab_cards.py, lab_render.py, tests/test_lab_render.py, scripts/test_lab_render.py. AC: card events in boxes + outro top-40%; final argv single encode, select, concat=n=3, -threads 2, tmp removed on failure; preview step-down; smoke offline.
- T7 [sonnet] lab.py, scripts/lab.py, scripts/bot.py, tests/test_lab_pipeline.py. AC: mocked e2e (listing, poll twice, ready, process, kind=lab draft, download deleted, review sent); Busy exit 0; stale recovery; too long/no audio/low disk rejected with notes; not configured inert.
- T8 [sonnet] lab_publish.py, recap_publish.py, pipeline.py, recap.py, analytics.py, tests/test_lab_publish.py, tests/test_lab_exclusions.py. AC: crash after each step never double uploads/captions/comments; synthetic=False; account_week, recap selection, episodes, learnings ignore lab; report keeps it.
- T9 [haiku] systemd/cybershorts-lab*.{service,timer,path}, cybershorts-draft.service, scripts/doctor.py, README "Lab walkthroughs" (bot user, read-only share, app password, .env, trusted_domains, optional ca_bundle, OBS path/settings (no duplicate remux), desktop sync, unit install commands, end screen in Studio, Telegram commands). AC: systemd-analyze verify clean; doctor --offline runs.
Wave 3 (optional)
- T10 [sonnet] lab_short.py + tests (+ synthetic=False for lab_short in pipeline.publish): span 30–55 s snapped to segment edges; vertical 1080x1920 blurred bg, landscape centred, karaoke captions below, hook on top; kind='lab_short' Short draft "Full walkthrough on my channel".
- T11 [sonnet] lab_ocr.py + tests: available(); frames fps=1/5 gray 1080p; tesseract --psm 11; 2 workers, 600 s budget; scan_text secret kinds; never raises.
Wave 4
- T12 [sonnet] full suite, pyflakes, all smokes, goldens; fix drift. Then Opus review incl. PNG frames.

## 8. Tests
- Offline: network, LLM, ffmpeg, whisper mocked; WebDAV via recorded PROPFIND XML + fake Session; stability via listing sequence + fake clock.
- Pure: argv, cut mapping (leading/trailing silence, back-to-back, freeze-only overlap, off switch), SRT, chapters, safety matrix, meta/ideas validation.
- Integration: publish idempotency (fake youtube raising at each step); exclusions (seed recap/lab/lab_short/regular → recap_candidates, account_week, next_episode, learnings); bot /lab routing + retry keyboard.
- Goldens untouched: test_shorts_ass_golden, test_sound_regression, ffmpeg_golden/*, recap_classic.
- Smoke scripts/test_lab_render.py (real ffmpeg): 60 s fake 1440p60 recording (testsrc2 + drawtext "terminal" lines, static stretches), audio sine bursts AM + anoisesrc floor with 0.5/1.5/4 s silences (one during on-screen motion); whole chain, whisper mocked (or tiny.en with --whisper); checks 1920x1080, 30 fps, duration = intro+edited+outro ±0.1 s, frames ±1, A/V drift < 1 frame, motion silence not cut; PNGs intro mid-fade, first main frame after a cut, outro at 6 s, thumbnail; prints per-stage wall time, peak RSS, 8-min extrapolation.
