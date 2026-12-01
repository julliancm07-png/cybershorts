import json
from unittest import mock

import pytest

from cybershorts import shorts_visuals as sv

SRC = ("Acme Gateway flaw\nAttackers are exploiting a bug in Acme Gateway on 4,000 servers. "
       "Acme patched it in version 7.4.3. Rated 9.8.")
SCRIPT = ("Your router may be under attack.\n\n"
          "Attackers are exploiting a bug in Acme Gateway on 4,000 servers.\n\n"
          "Acme patched it in version 7.4.3 so update soon.\n\n"
          "Update the device today.\n\n"
          "Follow for more.")
STORY = {"title": "Acme Gateway flaw", "summary": "Attackers are exploiting a bug in Acme Gateway on 4,000 servers. "
         "Acme patched it in version 7.4.3. Rated 9.8.", "article": ""}
DATA = {"script": SCRIPT}


class Cfg:
    openrouter_api_key = "k"

    def __init__(self, **vals):
        self.vals = vals

    def get(self, dotted, default=None):
        return self.vals.get(dotted, default)


CFG = Cfg()

GOOD_SCAM = {"type": "scam", "para": 2, "cue": "exploiting a bug in Acme", "channel": "sms", "sender": "Acme Support",
             "body": "Your Acme account is locked. Verify now: {link}", "flags": ["Urgent tone", "Odd link"]}
GOOD_STAT = {"type": "stat", "para": 2, "cue": "on 4,000 servers", "value": "4,000", "label": "servers hit"}
GOOD_FLOW = {"type": "flow", "para": 3, "cue": "patched it in version", "title": "Patch path",
             "nodes": [{"label": "Bug", "sub": ""}, {"label": "Patch", "sub": "7.4.3"}], "arrows": ["fix"]}
GOOD_HEAD = {"type": "headline", "para": 3, "cue": "so update soon", "text": "Acme Gateway under attack"}
GOOD_WORRY = {"level": 4, "label": "actively exploited", "action": "Update the device today"}


def run(raw, cfg=CFG):
    return sv.clean(raw, SRC, SCRIPT, cfg)


def test_good_matrix_kept():
    r = run({"worry": GOOD_WORRY, "scenes": [GOOD_SCAM, GOOD_STAT, GOOD_FLOW, GOOD_HEAD]})
    assert [s["type"] for s in r["scenes"]] == ["scam", "stat", "flow", "headline"]
    assert r["worry"] == {"level": 4, "label": "actively exploited", "action": "Update the device today"}
    assert r["dropped"] == []
    assert all({"type", "para", "cue"} <= set(s) for s in r["scenes"])


def test_bad_items_dropped_with_reasons():
    bad = [
        dict(GOOD_STAT, para=1),                                  # 0 para 1
        dict(GOOD_STAT, para=5),                                  # 1 para n
        dict(GOOD_STAT, type="mystery"),                          # 2 unknown type
        dict(GOOD_STAT, type="cve"),                              # 3 cve not LLM-allowed
        dict(GOOD_STAT, value="9,999"),                           # 4 number not in source
        dict(GOOD_SCAM, body="Call 555 123 4567 or visit {link}"),  # 5 phone
        dict(GOOD_HEAD, text="Lazarus hits Acme"),                # 6 name not in source
        dict(GOOD_HEAD, para="x"),                                # 7 bad para
        "junk",                                                   # 8 not an object
    ]
    r = run({"scenes": bad + [GOOD_HEAD]})
    assert [s["type"] for s in r["scenes"]] == ["headline"]
    assert r["scenes"][0]["text"] == GOOD_HEAD["text"]
    assert len(r["dropped"]) == len(bad)
    for i, d in enumerate(r["dropped"], 1):
        assert d.startswith(f"scene {i}"), d
    assert "para 1" in r["dropped"][0] and "para 5" in r["dropped"][1]
    assert "not allowed" in r["dropped"][2] and "not allowed" in r["dropped"][3]


@pytest.mark.parametrize("lv,want", [(9, 5), (0, 1), ("3", 3), (3.6, 4), (-2, 1), (True, None), (None, None),
                                     ("high", None), ([3], None), (float("nan"), None)])
def test_level_clamp(lv, want):
    r = run({"worry": dict(GOOD_WORRY, level=lv)})
    if want is None:
        assert r["worry"] is None
    else:
        assert r["worry"]["level"] == want


@pytest.mark.parametrize("action", [
    "Go to evil.com now", "Call 555 123 4567", "Visit https://x", "Email bob@corp.org", "Open 10.0.0.1",
    "Install Lazarus Shield",
])
def test_bad_action_blanked(action):
    r = run({"worry": dict(GOOD_WORRY, action=action)})
    assert r["worry"]["action"] == ""
    assert r["worry"]["level"] == 4
    assert any("worry action" in d for d in r["dropped"])


def test_action_trim_and_label():
    r = run({"worry": {"level": 2, "label": "rated 9.8 so " + "very " * 4, "action": "Update the device today " + "now " * 12}})
    assert len(r["worry"]["action"]) <= 70 and r["worry"]["action"].endswith("…")
    assert len(r["worry"]["label"]) <= 40
    r = run({"worry": {"level": 2, "label": "x" * 90, "action": "Update the device today"}})
    assert r["worry"]["label"] == "" and r["worry"]["action"]


def test_scam_flags_and_body_caps():
    sc = dict(GOOD_SCAM, flags=["Urgent tone here", "x" * 25, "Odd link"], body="Acme: " + "word " * 21 + "{link}")
    r = run({"scenes": [sc]})
    s = r["scenes"][0]
    assert all(len(f) <= 14 for f in s["flags"])
    assert len(s["flags"]) == 2 and s["flags"][1] == "Odd link"
    assert len(s["body"]) <= 110
    assert any("flag 2" in d for d in r["dropped"])


def test_scene_limit_and_config():
    many = [dict(GOOD_HEAD, text=f"Acme Gateway {i}") for i in range(6)]
    many = [dict(m, text="Acme Gateway") for m in many]
    assert len(run({"scenes": many})["scenes"]) == 4
    r = run({"scenes": [GOOD_STAT, GOOD_HEAD]}, Cfg(**{"shorts_v2.scenes": ["headline"]}))
    assert [s["type"] for s in r["scenes"]] == ["headline"] and len(r["dropped"]) == 1
    r = run({"worry": GOOD_WORRY, "scenes": [GOOD_HEAD]}, Cfg(**{"shorts_v2.worry_meter": False}))
    assert r["worry"] is None and len(r["scenes"]) == 1


def test_clean_never_raises():
    for raw in (None, [], "x", {"scenes": "x", "worry": 5}, {"scenes": [None, 3]}):
        r = sv.clean(raw, SRC, SCRIPT, CFG)
        assert r["scenes"] == [] and r["worry"] is None


def test_parse():
    assert sv.parse('```json\n{"worry": {"level": 3}}\n```')["worry"]["level"] == 3
    assert sv.parse('{"scenes": []}') == {"scenes": []}
    for bad in ("nope", '{"other": 1}'):
        with pytest.raises(ValueError):
            sv.parse(bad)


def test_source_text_and_prompt():
    card = {"cve_id": "CVE-2026-1111", "cvss": 9.1, "severity": "CRITICAL", "products": ["Acme"]}
    s = sv.source_text(dict(STORY, article="Long article."), card)
    assert "Acme Gateway flaw" in s and "Long article." in s and "CVE-2026-1111" in s and "9.1" in s
    m = sv.prompt(CFG, STORY, DATA)
    text = m[0]["content"] + m[1]["content"]
    for needle in ("consumer", "5 = act now", "{link}", "ONE concrete", "[P1]", "[P5]", "headline"):
        assert needle in text
    assert "cve" not in m[1]["content"].split("Scene types allowed:")[1].split("\n")[0]


def test_write_ok_and_args():
    raw = json.dumps({"worry": GOOD_WORRY, "scenes": [GOOD_STAT, dict(GOOD_STAT, para=1)]})
    with mock.patch("cybershorts.writer.chat", return_value=raw) as ch:
        out = sv.write_shorts_visuals(Cfg(**{"shorts_v2.model": "m/x", "shorts_v2.timeout_seconds": 12}), STORY, DATA)
    assert out["v"] == 1 and out["worry"]["level"] == 4 and len(out["scenes"]) == 1 and len(out["dropped"]) == 1
    kw = ch.call_args.kwargs
    assert kw["timeout"] == 12 and kw["model"] == "m/x" and kw["temperature"] == 0.4


def test_write_none_cases():
    with mock.patch("cybershorts.writer.chat", side_effect=RuntimeError("boom")):
        assert sv.write_shorts_visuals(CFG, STORY, DATA) is None
    with mock.patch("cybershorts.writer.chat", return_value="junk") as ch:
        assert sv.write_shorts_visuals(CFG, STORY, DATA) is None
    assert ch.call_count == 2
    with mock.patch("cybershorts.writer.chat", side_effect=["junk", json.dumps({"scenes": [GOOD_STAT]})]) as ch:
        assert len(sv.write_shorts_visuals(CFG, STORY, DATA)["scenes"]) == 1
    assert ch.call_count == 2
    with mock.patch("cybershorts.writer.chat", return_value=json.dumps({"worry": {"level": "x"}, "scenes": []})):
        assert sv.write_shorts_visuals(CFG, STORY, DATA) is None  # nothing valid
    with mock.patch("cybershorts.writer.chat") as ch:
        assert sv.write_shorts_visuals(Cfg(**{"shorts_v2.enabled": False}), STORY, DATA) is None
        assert sv.write_shorts_visuals(CFG, STORY, {"script": "one\n\ntwo"}) is None
    ch.assert_not_called()


def test_chat_timeout_kwarg():
    from cybershorts import writer
    resp = mock.Mock(status_code=200, ok=True)
    resp.json.return_value = {"choices": [{"message": {"content": "hi"}}]}
    with mock.patch("cybershorts.writer.requests.post", return_value=resp) as p:
        writer.chat(CFG, [], timeout=7)
        assert p.call_args.kwargs["timeout"] == 7
        writer.chat(CFG, [])
        assert p.call_args.kwargs["timeout"] == 90


def test_soft_facts_survive_plain_source():
    src = "Scammers send fake toll texts asking you to click a link."
    w = {"level": 3, "label": "Common scam · costs you if you click",
         "action": "Delete the text. Pay tolls only on the official toll site."}
    r = sv.clean({"worry": w}, src, SCRIPT, CFG)
    assert r["worry"]["label"] == w["label"] and r["worry"]["action"] == w["action"]
    assert r["dropped"] == []
    r = sv.clean({"worry": dict(w, label="Costs you 9,999 dollars", action="Pay 8,888 now")}, src, SCRIPT, CFG)
    assert r["worry"]["label"] == "" and r["worry"]["action"] == ""
    r = sv.clean({"worry": dict(w, action="Delete the text, then call Lazarus Shield")}, src, SCRIPT, CFG)
    assert r["worry"]["action"] == ""


def test_phone_numbers_dropped_everywhere():
    bad = [
        dict(GOOD_HEAD, text="Acme Gateway 555 123 4567"),
        dict(GOOD_STAT, value="4,000", label="servers 555-123-4567"),
        dict(GOOD_STAT, value="4,000", label="servers", context="1 800 555 0199"),
        dict(GOOD_FLOW, nodes=[{"label": "Bug", "sub": "555 123 4567"}, {"label": "Patch"}]),
        dict(GOOD_FLOW, arrows=["5551234567"]),
        dict(GOOD_SCAM, sender="+1 555 123 4567"),
    ]
    # the numbers are in the source, so only the phone check can stop them
    src = SRC + " Call 555 123 4567, 555-123-4567, 5551234567, 1 800 555 0199 or 555.123.4567 or +1 555 123 4567."
    r = sv.clean({"scenes": bad + [GOOD_HEAD]}, src, SCRIPT, CFG)
    assert [s["type"] for s in r["scenes"]] == ["headline"]
    assert sum("phone-like" in d for d in r["dropped"]) >= len(bad) - 2, r["dropped"]
    assert len(r["dropped"]) == len(bad), r["dropped"]
    r = sv.clean({"scenes": [dict(GOOD_SCAM, flags=["Odd link", "555.123.4567"])]}, src, SCRIPT, CFG)
    assert r["scenes"][0]["flags"] == ["Odd link"]
    r = sv.clean({"worry": dict(GOOD_WORRY, label="Call 555 123 4567")}, src, SCRIPT, CFG)
    assert r["worry"]["label"] == "" and any("worry label" in d for d in r["dropped"])


def test_cve_and_versions_not_phones():
    src = SRC + " CVE-2025-12345 fixed in 7.4.3."
    ok = dict(GOOD_HEAD, text="CVE-2025-12345 fixed in 7.4.3")
    r = sv.clean({"scenes": [ok]}, src, SCRIPT, CFG)
    assert len(r["scenes"]) == 1, r["dropped"]


def test_prompt_calibration_and_action_rule():
    text = sv.prompt(CFG, STORY, DATA)[0]["content"]
    assert "same step the script gives in P4" in text
    assert "most consumer stories are 2-3" in text and "only for confirmed widespread active" in text
    assert "sentence case" in text


def test_write_uses_single_chat_try():
    with mock.patch("cybershorts.writer.chat", return_value=json.dumps({"scenes": [GOOD_STAT]})) as ch:
        sv.write_shorts_visuals(CFG, STORY, DATA)
    assert ch.call_args.kwargs["retries"] == 1


def test_chat_retries_kwarg():
    import requests
    from cybershorts import writer
    with mock.patch("cybershorts.writer.requests.post", side_effect=requests.Timeout("t")) as p, \
            mock.patch("cybershorts.writer.time.sleep"):
        with pytest.raises(RuntimeError):
            writer.chat(CFG, [], retries=1)
        assert p.call_count == 1
        p.reset_mock()
        with pytest.raises(RuntimeError):
            writer.chat(CFG, [])
        assert p.call_count == 3
