# cybershorts

Automated IT and cybersecurity news Shorts. Each run picks a recent story from RSS feeds, writes a short script, narrates it with ElevenLabs (or local Kokoro/Piper), adds word-timed captions, b-roll and music, and sends the finished 1080x1920 video to Telegram for approval. Approved videos go to YouTube Shorts and to your TikTok inbox as drafts.

## Architecture

```mermaid
flowchart TD
    subgraph CT["Proxmox LXC (Debian 13) · systemd timers"]
        A["1. Pick a story<br/>dedupe by CVE, full article, breaking check"] --> B["2. Write + fact-check<br/>script in beats, 3 hooks, CVE card confirmed in code"]
        B --> C["3. Voice<br/>ElevenLabs v3, Kokoro/Piper fallback"]
        C --> D["4. Captions + render<br/>faster-whisper timing, ASS, FFmpeg"]
        D --> E["5. Human review<br/>Telegram approve / swap hook / reject"]
        E --> F["6. Publish<br/>upload + first comment"]
        F --> G["7. Learn (weekly)<br/>retention -> script guidance"]
        G -.-> B
    end
    S[(RSS, CISA KEV, NVD)] --- A
    O[OpenRouter] --- B
    V[ElevenLabs] --- C
    P[Pixabay b-roll] --- D
    T{{Telegram on phone}} --- E
    Y[YouTube + TikTok] --- F
    YA[YouTube Analytics] --- G
    style E stroke-width:3px
```

Every job reports failures to Telegram, and a weekly job makes an encrypted backup (see "Alerts and backups").

Runs on a small Debian server with Python 3.11+, systemd timers and no paid scheduler.

## Quick start

Debian LXC, as root. The LXC needs `features: nesting=1` (Proxmox: container Options > Features) or the systemd sandboxing options (`PrivateTmp`, `ProtectSystem`) fail.

```
apt install -y python3 python3-venv ffmpeg git fonts-dejavu-core
useradd --system --create-home --shell /usr/sbin/nologin cybershorts
# put the project in /opt/cybershorts, then:
chown -R cybershorts:cybershorts /opt/cybershorts
cd /opt/cybershorts
runuser -u cybershorts -- python3 -m venv .venv
runuser -u cybershorts -- .venv/bin/pip install -r requirements.txt
runuser -u cybershorts -- cp config.example.yaml config.yaml
runuser -u cybershorts -- cp .env.example .env
chmod 600 .env                      # then fill in the keys
cp systemd/cybershorts-*.service systemd/cybershorts-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cybershorts-bot.service cybershorts-draft.timer
```

Always run scripts as the service user, never as root. Root-owned 0600 token or db files make the service fail with permission errors:

```
runuser -u cybershorts -- /opt/cybershorts/.venv/bin/python scripts/doctor.py
runuser -u cybershorts -- /opt/cybershorts/.venv/bin/python scripts/auth_youtube.py
```

Google notes:
- The Google OAuth consent screen must be set to "In production". In "Testing" status the refresh token expires after 7 days.
- Videos uploaded through an unverified API project are forced to private until the project passes the YouTube API audit.

## Visual upgrades (v2)

- Karaoke captions: each word highlights as it is spoken (`captions.style`).
- Hook: a bold caption over the first seconds (`video.hook_seconds`).
- Branding: accent colors, a logo watermark, a progress bar and an end card (`branding`).
- Ken Burns motion on b-roll, capped at `broll.max_clips` clips (`broll.ken_burns`).
- Fact check: a second model pass checks the script against the article (`llm.fact_check`).

To add a watermark logo:

```
mkdir -p /opt/cybershorts/data/brand
cp logo.png /opt/cybershorts/data/brand/logo.png     # square PNG
chown -R cybershorts:cybershorts /opt/cybershorts/data/brand
```

Every feature can be switched off in `config.yaml`: `captions.style: plain`, `video.hook_seconds: 0`, `branding.progress_bar: false`, `branding.end_card: false`, `llm.fact_check: false`.

## v3 features

Deploy steps after pulling v3 (no new Python dependencies):

1. `csgit pull`, then `systemctl restart cybershorts-bot`.
2. Google Cloud: enable the YouTube Analytics API. Add the `youtube.force-ssl` and `yt-analytics.readonly` scopes to the OAuth consent screen.
3. Re-run `scripts/auth_youtube.py` (over an SSH tunnel) and tick every box. Then run `scripts/doctor.py`.
4. Install the timers: copy the `cybershorts-breaking` and `cybershorts-analytics` units to `/etc/systemd/system/`, run `systemctl daemon-reload`, then `systemctl enable --now cybershorts-breaking.timer cybershorts-analytics.timer`. The first breaking run only seeds the KEV list and creates no draft.
5. Optional: set `voice.engine: elevenlabs` and `voice.elevenlabs.model: eleven_v3` for audio tags (both are needed); add `NVD_API_KEY` to `.env`; tune `breaking.quiet_hours`, `breaking.daily_cap` and `series` in `config.yaml`.
6. Pin each auto-posted first comment in the YouTube app. The API cannot pin comments.
7. Learnings start once at least 6 videos are 48 hours old. Analytics lags 2-3 days.

Note: with an old `config.yaml` (one that lacks the v3 keys), every v3 feature defaults to on: breaking drafts (once the timer is enabled), first comments, NVD lookups, and the hook-pick LLM call. To turn them off, set `breaking.enabled: false`, `youtube.first_comment: false`, `data_card.nvd: false` and `llm.hooks: 1` (1 also disables alternate hooks and the hook-pick call).

**Shorts backgrounds.** Each paragraph of a Short gets stock footage that matches what it's about (the script writer suggests a scene per paragraph, e.g. "hospital hallway" for a hospital breach), falling back to the generic cyber pool. Clips used recently are never reused (last 300). `broll.variety: mixed` alternates story and cyber clips; `broll.variety: cyber` goes back to cyber-only footage.

## Growth features

These make the Shorts easier for regular viewers to follow and easier to find again. Each one can be switched off in `config.yaml`.

**Consumer-first story picking.** With `news.audience: consumer` (the default), each candidate gets a 0-10 relevance score for whether a regular person needs to know or do something about it. Scores are cached per story, and ranking mixes them with freshness using `news.consumer_weight`. `mixed` gives relevance half that weight. `pro` restores the old IT-pro picking and makes no relevance call.

**Plain-language scripts.** With `llm.consumer_angle: true`, the writer addresses a regular person, explains unavoidable terms in a few words, and ends with one concrete action for today. Stories that only affect businesses say so instead of inventing a consumer impact. Set it to `false` for the old script style.

**Channel promise.** `channel.promise` is a one-line promise. It opens YouTube descriptions and TikTok captions (`channel.promise_in_metadata`) and appears on the end card (`channel.promise_on_end_card`). Set `channel.promise` to `""` to turn it off everywhere.

**Numbered series.** Each draft's badge, title and caption carry its series episode number (`series.episodes`; templates in `series.badge_format`, `series.title_format` and `series.caption_format`). Stories that fit no listed series go to the "Daily Cyber Brief" catch-all (`series.default`; set `enabled: false` to drop it). Rejected drafts, failed drafts that never rendered, and rendered drafts you left unactioned (never uploaded or sent to TikTok) for `series.stale_hours` (default 48) don't count, so later drafts take their numbers on re-render; a published number is never reissued. When you tap Publish, the draft's number is checked against what is actually out in the series (published, partial or publishing only). If a rejected, failed or skipped draft left a gap, or another draft went out first, the Short is re-rendered with the right number before upload (the bot says "renumbered #5 → #4"; this takes a minute or two and may pick fresh b-roll). Rejecting a draft lists waiting drafts that will move up.

**Rotating follow lines.** The writer proposes a follow line tied to the story (`channel.cta`). If that line is missing, too long (`channel.cta_max_chars`), or the same as the last one used, the next line from `channel.ctas` is used. Set `channel.cta: false` to go back to `channel.sign_off`.

**Hook text.** The first seconds show a large hook line (`captions.hook_text`, with `captions.hook_text_seconds` and `captions.hook_text_max_words`). Set `captions.hook_text: false` to turn it off.

### Suggested bios

TikTok (80 characters max):

```
Cyber news that actually affects you, in under a minute. New one daily.
```

YouTube:

```
Cyber news that actually affects you, in under a minute.
Series: Scam of the Week, Patch This Now, CVE in 30s, Daily Cyber Brief.
New Shorts daily, recap every Sunday.
```

## Weekly recap

Every Sunday the bot makes a 6-8 minute in-depth landscape YouTube video (a 900-1,200 word script) of the week's top stories, drawn from the Shorts published that week. It has chapters, a thumbnail and an auto first comment. You get a preview in Telegram with two buttons, "Publish to YouTube" and "Reject". It is posted to YouTube only, not TikTok, so the Shorts can send viewers to the longer video. The video and Telegram label it with the channel's own count ("Week 1", "Week 2", ...; `recap.label`).

Recaps use a "newsroom" layout by default: animated scenes (a terminal, an attack flow, a big stat, a timeline and a scam message), plus key points, a what-to-do checklist and a transition card for each story. It uses no stock b-roll. Set `recap.layout: classic` to switch back to the old b-roll style. `recap.show_title` changes the title in the top bar. To turn off parts of the newsroom layout, set `recap.newsroom.key_points` or `recap.newsroom.checklist` to false, or remove scene types from `recap.newsroom.scenes`.

Newsroom is the default from this version. After updating, run `python scripts/test_recap_newsroom.py` once on the server: it renders a 30 s sample and checks size, duration and frame count and saves review frames (needs `fonts-dejavu-core`). Set `recap.layout: classic` to go back to the old layout.

Setup, as root:

```bash
csgit pull
cp /opt/cybershorts/systemd/cybershorts-recap.* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cybershorts-recap.timer
systemctl restart cybershorts-bot
```

Send `/recap` in Telegram to make one now (`/recap force` to remake this week's).

Notes:
- It runs Sundays at 09:30 ET and needs at least `recap.min_stories` (3) published Shorts that week.
- Each recap uses roughly 6,000-8,000 ElevenLabs credits (about one character per credit).
- Custom thumbnails need a phone-verified channel (youtube.com/verify). Without one, YouTube picks a frame and Telegram shows a warning.
- Restarting the bot while a `/recap` is rendering stops that run. The stopped run is recovered automatically: it is marked failed, and the next `/recap` or the weekly timer starts over instead of the week staying blocked.
- If a publish fails after the video is rendered, `/recap` will not remake it (that would re-spend the voice credits). Tap Publish to YouTube on it again, or send `/recap force` to remake.

## Sound kit

The sound kit is a set of ElevenLabs-generated sound effects: a hook at the start of each Short, a whoosh before beat changes, a breaking alert on breaking videos, a blip on the CVE data card, and a sting on the end card. It also includes an original theme and 3 background beds. The recap uses the theme and a bed.

Setup, as root, in `/opt/cybershorts`:

```bash
cd /opt/cybershorts
csgit pull
cs scripts/make_sound_kit.py --dry-run      # see prompts and estimated credits
cs scripts/make_sound_kit.py                # generate; each sound is sent to Telegram to listen
cs scripts/make_sound_kit.py --only hook,whoosh --variants 3   # retry ones you don't like
cs scripts/make_sound_kit.py --use hook=2   # keep variant 2
systemctl restart cybershorts-bot
```

Notes:

- Sound effects cost 40 credits per second (the whole SFX set is about 225 credits). ElevenLabs does not publish the music cost, so the estimate is about 3,500 credits for the theme and 3 beds. The script checks your balance first.
- Files live in `data/brand/sound/`. They are not in git and are included in the weekly backup.
- Generated music may be used commercially on paid ElevenLabs plans without attribution, but not resold as a library. Follow YouTube and TikTok rules for labelling AI-generated content.
- To turn it off, set `sound.enabled: false`. Videos then render exactly as before. `sound.sfx_on_tiktok: false` keeps TikTok without effects. When that clean TikTok version exists it is always what TikTok gets, even if `music.on_tiktok` is true: music is not added to it (an info line is logged). `music.prefer_kit: false` keeps your own music folder.

Which Shorts a recap uses: the best ones (by views) posted since the last recap you kept, at most 7 days back. A Short that was in a recap you published or are reviewing is never used again; rejecting a recap frees its Shorts. The "Week N" label counts calendar weeks since your first posted Short (drafts you never posted don't count). If it's wrong, tap Reject and send `/recap force week 2` (any number) to remake it with that label.

## Lab walkthroughs

Record a homelab walkthrough, drop it in a synced folder, and the bot turns it into a reviewable YouTube video.

**What it does.** On Friday the bot suggests three lab video ideas, built from this week's published Shorts. You record with OBS into a Nextcloud folder that syncs to the server. Every 15 minutes the bot checks that folder, and once a file has stopped changing for `lab.settle_seconds` (5 minutes) it processes it: audio cleanup, pause trimming (only where the screen is still), branded intro and outro, chapters, title and description written from what you said, captions uploaded as a YouTube caption track (not burned in), a thumbnail, safety flags with a scrub reminder, and a preview in Telegram with Publish and Reject buttons. Lab videos never count in recaps or series numbers.

**Setup.**

1. In Nextcloud, create a user named `shorts-lab`.
2. Share the folder `cybershorts-lab` with that user, read-only.
3. Log in as `shorts-lab` (or use an admin session to create it), open Personal settings → Security, and create an app password.
4. Add these lines to `.env`. The IP is an example; use your Nextcloud address:

   ```
   NEXTCLOUD_URL=https://192.168.0.234
   NEXTCLOUD_USER=shorts-lab
   NEXTCLOUD_APP_PASSWORD=...
   ```

   If Nextcloud lives under a subpath, include it: `NEXTCLOUD_URL=https://host/nextcloud` works.

5. If the bot reports "untrusted domain", add the IP to `trusted_domains` in Nextcloud's `config.php`.
6. If Nextcloud uses a self-signed certificate, either set `lab.verify_tls: false` (this works only for private or `.lan` hosts), or export the certificate and set `lab.ca_bundle` to its path.
7. In OBS, go to Settings → Output and set:
   - Recording path: the synced `cybershorts-lab` folder
   - Video: 1080p, 30 fps
   - Encoder: H.264; quality about CRF/CQP 22
   - Audio: if you record several tracks (for example mic plus desktop sound), set `lab.audio_track` to the zero-based track number of the mic (0 = the first track)
   - Recording format: MKV, with "Automatically remux to MP4" on. The bot ignores the leftover MKV, so you don't need to delete it.
8. Install the Nextcloud desktop client on the machine you record on, so the folder syncs.
9. Install the units, as root:

```bash
cd /opt/cybershorts && csgit pull
cp systemd/cybershorts-lab* systemd/cybershorts-draft.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cybershorts-lab.timer cybershorts-lab.path cybershorts-lab-ideas.timer
systemctl restart cybershorts-bot
cs scripts/doctor.py
```

**Telegram commands.**

- `/lab status`: what the bot has seen and processed
- `/lab ideas`: suggest this week's ideas now
- `/lab check`: look in the folder now
- `/lab redo [id]`: process a recording again (the last one if no id is given)

**Notes.**

- Processing takes about 15 to 25 minutes for an 8-minute recording. A recording is not started when the scheduled draft or recap job is due within `lab.quiet_before_jobs_minutes` (120); it waits until after that job. A run that is stopped (timeout or shutdown) marks the recording failed; send `/lab redo` to retry.
- After publishing, set the end screen in YouTube Studio. The last 12 seconds of the video are reserved for it, but the API can't set end screens.
- Only record your own lab and devices.

## Shorts v2

Shorts v2 adds motion scenes, a Worry Meter and faster cuts to each Short.

- **Scenes.** Up to `shorts_v2.scenes_max` (3) short animated panels on paragraphs 2 to n-1 of the script: a scam message (`scam`), a big number (`stat`), an attack flow (`flow`), a terminal, or a headline. The CVE data card is shown as a `cve` scene automatically when one is confirmed. Scenes never cover the hook, the end card or the CTA.
- **Worry Meter.** A 1-5 level with one "DO THIS" action, shown near the end of the Short (`shorts_v2.worry_meter`). The action never contains links, phone numbers or site names.
- **Punch-ins.** Long beats are split into cuts of at most `shorts_v2.cut_max_s` seconds, and every other cut zooms slightly (`shorts_v2.punch_scale`).
- **Captions** sit lower (`shorts_v2.caption_y`, 0.77) for the whole video whenever v2 is on, so they never sit on top of the scenes. A dark scrim (from y=210, below the watermark) dims only the footage behind a scene; captions, handle and title stay at full brightness.

Graphics glide in and out with easing (`shorts_v2.motion`, timings in `ease_in_ms`, `ease_out_ms`, `stagger_ms`, `slide_px`), and the footage softly blurs behind them (`blur_behind`, `blur_sigma`, `blur_ramp_s`). Set `motion: false` for the static v2 look, or `blur_behind: false` to keep the footage sharp.

The LLM result is saved on the draft, so `/redo` and re-renders reuse it and do not call the model again. If the call fails or times out, the Short renders plainly.

Other keys: `shorts_v2.model` (empty = `llm.model`), `timeout_seconds`, `min_scene_s`, `max_scene_s`, `footage_gap_s`, `max_cover`, `worry_min_s`, `worry_max_s`, `scrim_opacity`, `punch_in`, `scene_sfx` (a card sound effect as each scene starts).

**To turn it off**, set this in `config.yaml`:

```yaml
shorts_v2:
  enabled: false
```

**Smoke test** (offline, no API keys; writes review frames to `/tmp/sv2` by default):

```
python scripts/test_shorts_v2.py --out /tmp/sv2
```

## Alerts and backups

**Failure alerts.** Every job (draft, breaking, analytics, backup) and the bot sends a Telegram message when it fails. The message includes the last log lines, with secrets removed, and a tip for common causes like no credits, an expired login, a full disk, or no internet. A job that keeps failing alerts at most once every `alerts.repeat_minutes` (180), and sends one "working again" note when it recovers.

**Backups.** `scripts/backup.py` saves `.env`, `config.yaml`, `client_secret.json`, the YouTube/TikTok logins, `learnings.md`, `data/brand/` and a consistent copy of the database to `data/backups/`, keeping the last 8. Videos, b-roll, music and voice models are not included. If `BACKUP_PASSPHRASE` is set in `.env`, the archive is encrypted with AES-256 and also sent to your Telegram chat as an off-site copy. Keep the passphrase in your password manager, because a backup can't be restored without it.

Setup, as root:

```bash
csgit pull
cp /opt/cybershorts/systemd/cybershorts-*.service /opt/cybershorts/systemd/cybershorts-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cybershorts-backup.timer
systemctl restart cybershorts-bot
cs scripts/alert.py --test         # you should get a test alert in Telegram
cs scripts/backup.py               # first backup now
```

**Uptime Kuma (optional).** In Kuma add a Push monitor, set its Heartbeat Interval to 360 seconds, and put its push URL in `.env` as `HEALTHCHECK_URL` (use the plain `http://<kuma-ip>:3001/api/push/<token>` form; a self-signed https URL needs `health.verify_tls: false`). The bot pings it every 5 minutes, so the monitor shows whether the bot is alive; job failures still come as Telegram alerts. `cs scripts/doctor.py` tests the URL and prints the exact problem if it fails.

Restore on a fresh container:

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in cybershorts-XXXX.tar.gz.enc -out restore.tar.gz
tar xzf restore.tar.gz             # -> cybershorts/.env, config.yaml, data/...
cp -a cybershorts/. /opt/cybershorts/ && chown -R cybershorts:cybershorts /opt/cybershorts
```

For the whole container, also schedule a Proxmox backup: Datacenter > Backup > Add, select CT 111, choose weekly, mode Snapshot, retention "keep last 4". That copy sits on the same disk as the container, so the encrypted Telegram copy is the one that survives a dead drive.

## Commands

```
python scripts/make_draft.py      # create one draft now (also run by the timer)
python scripts/recap.py --force   # make this week's recap now
python scripts/bot.py             # Telegram review bot (long-running, run by systemd)
python scripts/make_sound_kit.py --dry-run   # preview the sound kit cost
python scripts/breaking.py --dry-run      # show what a breaking run would do; no draft, no Telegram, no seen/used/urgency marks; still fetches feeds and calls the LLM
python scripts/backup.py --no-telegram   # back up now, keep it local only
python scripts/alert.py --test           # send a test failure alert
python scripts/analytics.py --no-telegram # pull stats and update learnings without the Telegram report
python scripts/doctor.py          # check config, FFmpeg, fonts, tokens and API keys
python scripts/lab.py poll             # check the Nextcloud lab folder now and process a ready recording
python scripts/lab.py ideas --force # suggest this week's lab video ideas now
python scripts/test_render.py     # offline render smoke test (no network)
python scripts/test_recap_newsroom.py   # render a 30 s newsroom sample
python -m unittest discover -s tests -v   # unit tests (stdlib only)
```

Secrets live in `.env`. Settings live in `config.yaml` (copy from `config.example.yaml`).

## Background music

Drop licensed instrumental tracks (mp3/m4a/wav) into `/opt/cybershorts/data/music/`
(e.g. YouTube Studio → Audio library → filter "Attribution not required").
Each draft picks one at random (never the same twice in a row), mixes it quietly under
the narration and ducks it while the voice talks. The music version goes to YouTube and the
Telegram preview; TikTok gets the clean version so you can add a TikTok sound in the app
(`music.on_tiktok: true` to send the music version there too). No tracks = no music.
