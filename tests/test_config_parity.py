"""config.DEFAULTS must equal config.example.yaml, and an empty config.yaml must load every key."""
import os
import tempfile
import unittest
from pathlib import Path

import yaml

from cybershorts import config

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "config.example.yaml"
ENV_EXAMPLE = REPO / ".env.example"

# Every key added in v3, as a dotted path. Each must exist in DEFAULTS and in the example YAML.
V3_KEYS = [
    "voice.elevenlabs.tag_models",
    "voice.elevenlabs.audio_tags",
    "voice.elevenlabs.allowed_tags",
    "voice.elevenlabs.max_tags",
    "llm.hooks",
    "llm.hook_model",
    "youtube.first_comment",
    "series.enabled",
    "series.items",
    "data_card.enabled",
    "data_card.nvd",
    "data_card.seconds",
    "breaking.enabled",
    "breaking.kev",
    "breaking.rss_urgency",
    "breaking.urgency_threshold",
    "breaking.rss_max_age_minutes",
    "breaking.max_score_items",
    "breaking.urgency_model",
    "breaking.daily_cap",
    "breaking.quiet_hours",
    "breaking.timezone",
    "breaking.kev_max_age_days",
    "breaking.badge",
    "breaking.badge_color",
    "breaking.title_prefix",
    "analytics.enabled",
    "analytics.lookback_days",
    "analytics.min_age_hours",
    "analytics.min_videos",
    "analytics.top_n",
    "analytics.learnings_max_chars",
    "analytics.use_learnings",
    "analytics.report",
    "analytics.model",
]

# Every recap.* key (weekly long-form recap), as a dotted path. Each must exist in DEFAULTS and in the example YAML.
RECAP_KEYS = [
    "recap.label",
    "recap.enabled",
    "recap.stories",
    "recap.min_stories",
    "recap.lookback_days",
    "recap.timezone",
    "recap.model",
    "recap.target_words",
    "recap.fetch_article",
    "recap.max_article_chars",
    "recap.max_audio_tags",
    "recap.title_prefix",
    "recap.subscribe_line",
    "recap.category_id",
    "recap.width",
    "recap.height",
    "recap.fps",
    "recap.crf",
    "recap.preset",
    "recap.render_timeout",
    "recap.broll_per_part",
    "recap.max_clips",
    "recap.caption_font_size",
    "recap.words_per_chunk",
    "recap.title_card_seconds",
    "recap.lock_timeout",
    "recap.preview.width",
    "recap.preview.height",
    "recap.preview.max_mb",
    "recap.preview.audio_kbps",
    "recap.preview.max_kbps",
]


# Every newsroom recap key (recap.layout/broll/show_title and recap.newsroom.*), as dotted paths.
NEWSROOM_KEYS = [
    "recap.layout",
    "recap.broll",
    "recap.show_title",
    "recap.newsroom.transition_seconds",
    "recap.newsroom.scene_seconds",
    "recap.newsroom.scene_min_seconds",
    "recap.newsroom.scene_max_seconds",
    "recap.newsroom.scenes",
    "recap.newsroom.key_points",
    "recap.newsroom.max_key_points",
    "recap.newsroom.checklist",
    "recap.newsroom.caption_font_size",
    "recap.newsroom.caption_max_chars",
    "recap.newsroom.scanline",
    "recap.newsroom.bg_colors",
    "recap.newsroom.panel_color",
]


# Every growth key (consumer-first picking, promise, CTAs, hook text, numbered series, subscribers), as dotted paths.
GROWTH_KEYS = [
    "channel.promise",
    "channel.promise_in_metadata",
    "channel.promise_on_end_card",
    "channel.cta",
    "channel.cta_max_chars",
    "channel.ctas",
    "news.audience",
    "news.consumer_weight",
    "news.relevance_model",
    "news.pick_pool",
    "news.min_consumer_score",
    "news.big_story_floor",
    "llm.consumer_angle",
    "captions.hook_text",
    "captions.hook_text_seconds",
    "captions.hook_text_max_words",
    "branding.end_card_cta_max_seconds",
    "series.episodes",
    "series.stale_hours",
    "series.badge_format",
    "series.title_format",
    "series.caption_format",
    "series.default.enabled",
    "series.default.name",
    "series.default.hashtag",
    "series.default.badge",
    "series.default.breaking",
    "analytics.subscribers",
]


# Every lab.* key (Nextcloud lab walkthroughs), as dotted paths. Each must exist in DEFAULTS and in the example YAML.
LAB_KEYS = [
    "lab.enabled",
    "lab.folder",
    "lab.verify_tls",
    "lab.ca_bundle",
    "lab.extensions",
    "lab.settle_seconds",
    "lab.max_mb",
    "lab.min_free_mb",
    "lab.max_minutes",
    "lab.audio_track",
    "lab.denoise",
    "lab.highpass_hz",
    "lab.loudness.i",
    "lab.loudness.tp",
    "lab.loudness.lra",
    "lab.trim_silence",
    "lab.max_silence",
    "lab.keep_silence",
    "lab.silence_db",
    "lab.static_only",
    "lab.whisper_model",
    "lab.whisper_prompt",
    "lab.language",
    "lab.model",
    "lab.inventory",
    "lab.allowed_domains",
    "lab.intro_seconds",
    "lab.outro_seconds",
    "lab.width",
    "lab.height",
    "lab.fps",
    "lab.crf",
    "lab.preset",
    "lab.render_timeout",
    "lab.category_id",
    "lab.privacy",
    "lab.captions",
    "lab.caption_name",
    "lab.first_comment",
    "lab.subscribe_line",
    "lab.ocr_check",
    "lab.ocr_every_seconds",
    "lab.make_short",
    "lab.ideas.enabled",
    "lab.ideas.count",
    "lab.preview.height",
    "lab.preview.fps",
    "lab.preview.max_mb",
    "lab.preview.min_kbps_720",
    "lab.poll_alert_after",
    "lab.quiet_before_jobs_minutes",
]


# Every sound.* key (ElevenLabs sound kit) plus music.prefer_kit, as dotted paths. Each must exist in DEFAULTS and in the example YAML.
SOUND_KEYS = [
    "sound.enabled",
    "sound.folder",
    "sound.sfx_on_tiktok",
    "sound.sfx_model",
    "sound.music_model",
    "sound.output_format",
    "sound.prompt_influence",
    "sound.whoosh_lead",
    "sound.min_gap",
    "sound.limit",
    "sound.gain_db.hook",
    "sound.gain_db.whoosh",
    "sound.gain_db.breaking",
    "sound.gain_db.card",
    "sound.gain_db.outro",
    "sound.recap.theme_db",
    "sound.recap.bed_db",
    "sound.recap.duck",
    "sound.credits.sfx_per_second",
    "sound.credits.music_per_minute",
    "sound.kit",
    "music.prefer_kit",
]


# Every shorts_v2.* key (motion scenes, Worry Meter, punch-in cuts), as dotted paths.
SHORTS_V2_KEYS = [
    "shorts_v2.enabled",
    "shorts_v2.model",
    "shorts_v2.timeout_seconds",
    "shorts_v2.scenes",
    "shorts_v2.scenes_max",
    "shorts_v2.min_scene_s",
    "shorts_v2.max_scene_s",
    "shorts_v2.footage_gap_s",
    "shorts_v2.max_cover",
    "shorts_v2.worry_meter",
    "shorts_v2.worry_min_s",
    "shorts_v2.worry_max_s",
    "shorts_v2.scrim_opacity",
    "shorts_v2.caption_y",
    "shorts_v2.punch_in",
    "shorts_v2.punch_scale",
    "shorts_v2.cut_max_s",
    "shorts_v2.scene_sfx",
    "shorts_v2.motion",
    "shorts_v2.ease_in_ms",
    "shorts_v2.ease_out_ms",
    "shorts_v2.stagger_ms",
    "shorts_v2.slide_px",
    "shorts_v2.blur_behind",
    "shorts_v2.blur_sigma",
    "shorts_v2.blur_ramp_s",
]


def _diff(a, b, path="") -> list[str]:
    """Return human-readable differences between two parsed structures (strict on types)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b), key=str):
            p = f"{path}.{k}" if path else str(k)
            if k not in a:
                out.append(f"{p}: missing from DEFAULTS")
            elif k not in b:
                out.append(f"{p}: missing from example YAML")
            else:
                out.extend(_diff(a[k], b[k], p))
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: list length {len(a)} != {len(b)}"]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(_diff(x, y, f"{path}[{i}]"))
        return out
    if type(a) is not type(b) or a != b:
        return [f"{path}: DEFAULTS={a!r} YAML={b!r}"]
    return []


def _get(raw: dict, dotted: str):
    cur = raw
    for part in dotted.split("."):
        cur = cur[part]
    return cur


class ConfigParityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_app_dir = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old_app_dir is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app_dir
        self._tmp.cleanup()

    def _example(self):
        return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))

    def test_example_yaml_matches_defaults_recursively(self):
        diffs = _diff(config.DEFAULTS, self._example())
        self.assertEqual(diffs, [], "DEFAULTS and config.example.yaml differ:\n" + "\n".join(diffs))

    def test_example_yaml_loads_as_mapping(self):
        self.assertIsInstance(self._example(), dict)

    def test_v3_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in V3_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_recap_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in RECAP_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_newsroom_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in NEWSROOM_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_growth_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in GROWTH_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_lab_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in LAB_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_shorts_v2_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in SHORTS_V2_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_sound_keys_exist_in_defaults_and_example(self):
        example = self._example()
        for dotted in SOUND_KEYS:
            with self.subTest(key=dotted):
                _get(config.DEFAULTS, dotted)
                _get(example, dotted)

    def test_empty_config_yaml_loads_every_key(self):
        (Path(self._tmp.name) / "config.yaml").write_text("", encoding="utf-8")
        cfg = config.load()
        diffs = _diff(config.DEFAULTS, cfg.raw)
        self.assertEqual(diffs, [], "empty config.yaml did not yield DEFAULTS:\n" + "\n".join(diffs))
        for dotted in V3_KEYS + SOUND_KEYS + NEWSROOM_KEYS + GROWTH_KEYS + LAB_KEYS + SHORTS_V2_KEYS:
            with self.subTest(key=dotted):
                _get(cfg.raw, dotted)

    def test_config_yaml_overrides_one_v3_key_and_keeps_the_rest(self):
        (Path(self._tmp.name) / "config.yaml").write_text(
            "breaking:\n  daily_cap: 5\n", encoding="utf-8")
        cfg = config.load()
        self.assertEqual(cfg.get("breaking.daily_cap"), 5)
        self.assertEqual(cfg.get("breaking.badge"), "BREAKING")
        self.assertEqual(cfg.get("series.items")[0]["hashtag"], "PatchThisNow")

    def test_env_example_lists_exactly_the_secret_keys(self):
        keys = set()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            keys.add(line.split("=", 1)[0].strip())
        self.assertEqual(keys, set(config.SECRET_KEYS))

    def test_nextcloud_secrets_become_config_attributes(self):
        for key in ("NEXTCLOUD_URL", "NEXTCLOUD_USER", "NEXTCLOUD_APP_PASSWORD"):
            self.assertIn(key, config.SECRET_KEYS)
        cfg = config.Config(Path(self._tmp.name), {}, {"NEXTCLOUD_APP_PASSWORD": "pw"})
        self.assertEqual(cfg.nextcloud_app_password, "pw")
        self.assertEqual(cfg.nextcloud_url, "")

    def test_nvd_api_key_is_a_secret(self):
        self.assertIn("NVD_API_KEY", config.SECRET_KEYS)
        self.assertIn("NVD_API_KEY=", ENV_EXAMPLE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
