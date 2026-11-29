"""Lab metadata: prompt, chapters, fact hard/soft split, safety stripping, description, retry/fallback."""
import copy
import json
from pathlib import Path
from unittest import mock

import pytest

from cybershorts import config, lab_meta, lab_safety, recap

FIX = json.loads((Path(__file__).parent / "fixtures" / "lab_llm_meta.json").read_text())
SEGS = FIX["segments"]


def make_cfg(**lab):
    cfg = config.Config(Path("/tmp/lab-meta-test"), copy.deepcopy(config.DEFAULTS), {"OPENROUTER_API_KEY": "k"})
    cfg.raw.setdefault("lab", {}).update(lab)
    return cfg


def llm(**over):
    d = copy.deepcopy(FIX["llm"])
    d.update(over)
    return d


def validate(raw, cfg=None, **kw):
    cfg = cfg or make_cfg()
    t = lab_meta.transcript_text(SEGS)
    return lab_meta.validate_meta(raw, transcript=t, segments=SEGS, edited_dur=300, intro_s=3, total=315,
                                  cfg=cfg, name=FIX["name"], **kw)


# --- chapters -------------------------------------------------------------------------
def ch(*pairs):
    return [{"start_seconds": s, "title": t} for s, t in pairs]


def test_chapters_valid():
    out, why = lab_meta.clean_chapters(ch((0, "A"), (30, "B"), (90, "C")), 300)
    assert out == [(0, "A"), (30, "B"), (90, "C")] and why == ""


def test_chapters_sorted_deduped_first_snapped():
    out, why = lab_meta.clean_chapters(ch((90, "C"), (4, "A"), (30, "B"), (30, "B2")), 300)
    assert out == [(0, "A"), (30, "B"), (90, "C")]


def test_chapters_float_strings_and_titles():
    out, _ = lab_meta.clean_chapters(ch(("0", "A"), (30.0, "<b>B</b>"), (90, "C https://x.com")), 300)
    assert [c[0] for c in out] == [0, 30, 90]
    assert out[1][1] == "B" and "x.com" not in out[2][1]


@pytest.mark.parametrize("raw", [
    None, [], "x", ch((0, "A"), (30, "B")),                          # too few
    ch((0, "A"), (5, "B"), (40, "C")),                                # gap < 10
    ch((20, "A"), (40, "B"), (90, "C")),                              # first not near 0
    ch((0, "A"), (30, ""), (60, "C"), (70, " ")),                     # empty titles dropped -> 2 left
    ch((0, "A"), (30, "B"), (295, "C")),                              # last within 10 s of the end
    ch((0, "A"), (-5, "B"), (30, "C")),                               # negative dropped -> 2 left
    [{"start_seconds": "x", "title": "A"}, 3, None],
])
def test_chapters_invalid(raw):
    out, why = lab_meta.clean_chapters(raw, 300)
    assert out == [] and why


def test_chapters_last_boundary():
    out, _ = lab_meta.clean_chapters(ch((0, "A"), (30, "B"), (290, "C")), 300)
    assert out[-1][0] == 290


def test_shift_chapters_and_validity():
    base = [(0, "A"), (30, "B"), (90, "C")]
    sh = lab_meta.shift_chapters(base, 3)
    assert sh == [(0, "A"), (33, "B"), (93, "C")]
    assert recap.valid_chapters(sh, 300 + 3 + 12)
    assert lab_meta.shift_chapters(base, 0) == base


def test_validate_shifts_chapters():
    m = validate(llm())
    assert m["chapters"][0][0] == 0 and m["chapters"][1][0] == 23
    assert recap.valid_chapters(m["chapters"], 315)
    assert m["thumbnail_at"] == 138.0 and m["thumbnail_at_edited"] == 135.0


def test_validate_bad_chapters_warn():
    m = validate(llm(chapters=ch((0, "A"), (3, "B"))))
    assert m["chapters"] == [] and any("no chapters" in w for w in m["warnings"])


# --- facts: hard vs soft ----------------------------------------------------------------
def test_hard_fact_title_falls_back():
    m = validate(llm(title="Patching CVE-2026-9999 on Proxmox"))
    assert m["title"] == "Lab walkthrough: 2026-11-29 vlan lab"
    assert any("dropped the title" in w and "cve" in w for w in m["warnings"])


def test_hard_fact_summary_dropped_step_dropped():
    m = validate(llm(summary="I patched 4000 servers.", key_steps=["Create VLAN 20 on the switch",
                    "Upgrade to version 9.9.9", "Tag the Proxmox bridge", "Move the Kali VM onto VLAN 20"]))
    assert m["summary"] == ""
    assert "Upgrade to version 9.9.9" not in m["key_steps"] and len(m["key_steps"]) == 3
    assert sum("dropped" in w for w in m["warnings"]) == 2


def test_hard_fact_thumbnail_fallback():
    m = validate(llm(thumbnail_text="900 PERCENT FASTER"))
    assert m["thumbnail_text"] == lab_meta.THUMB_FALLBACK


def test_soft_name_failure_keeps_field():
    m = validate(llm(title="Segmenting my Proxmox lab with Zeekian logs"))
    assert "Zeekian" in m["title"]
    assert any("unverified" in w and "Zeekian" in w for w in m["warnings"])
    assert not any("dropped" in w for w in m["warnings"])


def test_good_fixture_clean():
    m = validate(llm())
    assert m["warnings"] == [] and not m["fallback"]
    assert m["title"] == "Segmenting my Proxmox lab with VLAN 20"
    assert m["thumbnail_text"] == "VLAN 20 LAB"
    assert m["first_comment"].endswith("?")
    assert len(m["key_steps"]) == 4 and m["hashtags"] == ["homelab", "proxmox", "vlan"]


# --- safety stripping ---------------------------------------------------------------------
def test_generated_fields_stripped():
    m = validate(llm(title="Lab at https://evil.com and 8.8.8.8 with VLAN 20",
                     summary="Mail me@gmail.com. I use VLAN 20 on the Proxmox switch via nmap.example.com",
                     first_comment="Visit pve.mycorp.com, which VLAN do you use?",
                     tags=["proxmox", "evil.com", "me@gmail.com"]))
    flat = json.dumps(m)
    for bad in ("evil", "8.8.8.8", "gmail", "mycorp"):
        assert bad not in flat
    assert any("removed" in w for w in m["warnings"])


def test_tags_hashtags_and_comment_rules():
    m = validate(llm(first_comment="No question mark here", tags="a, b", hashtags=[]))
    assert m["first_comment"] == ""
    assert m["hashtags"] == m["tags"][:3]
    assert len(validate(llm(hashtags=["a", "b", "c", "d", "e"]))["hashtags"]) == 3


def test_thumbnail_at_range():
    assert validate(llm(thumbnail_at=1))["thumbnail_at_edited"] == 75.0
    assert validate(llm(thumbnail_at=299.5))["thumbnail_at_edited"] == 75.0
    assert validate(llm(thumbnail_at="x"))["thumbnail_at_edited"] == 75.0
    assert validate(llm(thumbnail_at=2))["thumbnail_at_edited"] == 2.0


def test_short_span_only_when_enabled():
    assert validate(llm())["short_span"] is None
    m = validate(llm(), cfg=make_cfg(make_short=True))
    assert m["short_span"]["start_seconds"] == 130.0 and m["short_span"]["hook"].startswith("Does")
    bad = validate(llm(short_span={"start_seconds": 10, "end_seconds": 12, "hook": "x"}),
                   cfg=make_cfg(make_short=True))
    assert bad["short_span"] is None


def test_validate_never_raises():
    for raw in (None, "text", [], {"title": object()}, {"chapters": 5, "key_steps": "x", "tags": 5}):
        m = validate(raw)
        assert m["title"].startswith("Lab walkthrough") or m["title"]
        assert isinstance(m["warnings"], list)


def test_transcript_scrubbed_before_llm():
    segs = [{"start": 1, "end": 4, "text": "the password is hunter2 and mail me@gmail.com or see 8.8.8.8"}]
    t = lab_meta.transcript_text(segs)
    assert "hunter2" not in t and "gmail" not in t and "8.8.8.8" not in t
    assert t.startswith("[00:01]")
    assert len(lab_meta.transcript_text(SEGS, 80)) <= 80


def test_prompt_content():
    msgs = lab_meta.prompt(make_cfg(), "[00:01] hi", 300, want_short=True)
    text = " ".join(m["content"] for m in msgs)
    assert "ONLY what is said in the transcript" in text and "short_span" in text and "[00:01] hi" in text
    assert "short_span" not in " ".join(m["content"] for m in lab_meta.prompt(make_cfg(), "x", 60, want_short=False))


# --- description -------------------------------------------------------------------------
def test_build_description():
    cfg = make_cfg()
    m = validate(llm())
    d = lab_meta.build_description(cfg, m, m["chapters"])
    assert "In this video\n• Create VLAN 20" in d
    assert "Chapters\n00:00 Intro\n00:23 Create the VLAN" in d
    assert lab_safety.SAFETY_LINE in d and "New cyber news Shorts daily." in d
    assert d.rstrip().endswith("#homelab #proxmox #vlan")
    assert "http" not in d
    assert d.index("In this video") < d.index("Chapters") < d.index(lab_safety.SAFETY_LINE)


def test_build_description_no_chapters_and_cap():
    cfg = make_cfg()
    m = validate(llm())
    assert "Chapters" not in lab_meta.build_description(cfg, m, [])
    big = dict(m, summary="word " * 2000, key_steps=["s" * 85] * 6)
    d = lab_meta.build_description(cfg, big, m["chapters"])
    assert len(d.encode()) <= 4900 and lab_safety.SAFETY_LINE in d and d.rstrip().endswith("#vlan")


# --- write_meta: LLM mocked ---------------------------------------------------------------
def write(responses, cfg=None):
    cfg = cfg or make_cfg()
    with mock.patch.object(lab_meta.writer, "chat", side_effect=responses) as chat:
        out = lab_meta.write_meta(cfg, SEGS, 300, intro_s=3, total=315, name=FIX["name"])
    return out, chat


def test_write_meta_ok():
    out, chat = write([json.dumps(FIX["llm"])])
    assert chat.call_count == 1 and not out["fallback"]
    assert chat.call_args.kwargs["temperature"] == 0.4 and chat.call_args.kwargs["model"] is None
    sent = " ".join(m["content"] for m in chat.call_args.args[1])
    assert "segmenting my Proxmox lab" in sent


def test_write_meta_model_override_and_fenced_json():
    out, chat = write(["```json\n" + json.dumps(FIX["llm"]) + "\n```"], make_cfg(model="x/y"))
    assert chat.call_args.kwargs["model"] == "x/y" and out["title"].startswith("Segmenting")


def test_write_meta_retry_then_ok():
    out, chat = write(["garbage", json.dumps(FIX["llm"])])
    assert chat.call_count == 2 and not out["fallback"]


def test_write_meta_retry_then_fallback():
    out, chat = write(["garbage", "{}", json.dumps(FIX["llm"])])
    assert chat.call_count == 2
    assert out["fallback"] and out["title"].startswith("Lab walkthrough")
    assert any("edit in Studio" in w for w in out["warnings"])
    assert out["chapters"] == [] and out["first_comment"] == ""


def test_write_meta_llm_error_falls_back_without_retry():
    out, chat = write([RuntimeError("down")])
    assert chat.call_count == 1 and out["fallback"]


def test_fallback_meta_shape():
    m = lab_meta.fallback_meta(make_cfg(), "My_Recording.mkv", edited_dur=200, intro_s=3)
    assert m["title"] == "Lab walkthrough: My Recording" and m["thumbnail_at"] == 53.0
    assert lab_meta.fallback_title("") == "Lab walkthrough"
