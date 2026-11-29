"""Weekly lab ideas: validation, short_ids subset, safety default, formatting, idempotency, zero-Shorts note."""
import copy
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from cybershorts import config, db, lab_ideas, recap

FIX = json.loads((Path(__file__).parent / "fixtures" / "lab_llm_ideas.json").read_text())
SHORTS = FIX["shorts"]


def idea(**over):
    d = copy.deepcopy(FIX["llm"]["ideas"][0])
    d.update(over)
    return d


def val(ideas, **kw):
    return lab_ideas.validate_ideas({"ideas": ideas}, SHORTS, **kw)


# --- validation -----------------------------------------------------------------------
def test_fixture_validates():
    out = lab_ideas.validate_ideas(FIX["llm"], SHORTS)
    assert len(out) == 2 and out[1]["short_ids"] == [12, 13]
    assert out[0]["flags"] == [] and out[0]["est_minutes"] == 6


@pytest.mark.parametrize("raw", [None, [], {}, {"ideas": "x"}, {"ideas": []}, {"ideas": [1, "x"]}])
def test_structural_errors_raise(raw):
    with pytest.raises(ValueError):
        lab_ideas.validate_ideas(raw, SHORTS)


def test_count_limit():
    many = [idea(title=f"Idea {i}") for i in range(6)]
    assert len(val(many, count=3)) == 3
    assert len(val(many, count=5)) == 5


def test_points_rules():
    assert len(val([idea(talking_points=["a", "b", "c", "d", "e", "f", "g", "h", "i"])])[0]["talking_points"]) == 7
    with pytest.raises(ValueError):
        val([idea(talking_points=["a", "b", "c"])])
    out = val([idea(talking_points=["a", "b", "c", "d", "x" * 200, "y" * 100])])[0]["talking_points"]
    assert out[-1] == "y" * 90 and len(out) == 5 and all(len(p) <= 90 for p in out)


def test_length_caps_truncate_or_drop():
    out = val([idea(title="T" * 80)])[0]
    assert out["title"] == "T" * 70
    assert val([idea(title="T" * 106, news_hook="h"), idea(title="ok")])[0]["title"] == "ok"
    assert len(val([idea(lab_angle="a" * 250)])[0]["lab_angle"]) == 200
    with pytest.raises(ValueError):
        val([idea(lab_angle="a" * 301)])


def test_short_ids_subset():
    assert val([idea(short_ids=[11, 99, "12", True, "x", 11])])[0]["short_ids"] == [11, 12]
    with pytest.raises(ValueError):
        val([idea(short_ids=[99, 100])])
    with pytest.raises(ValueError):
        val([idea(short_ids="11")])


def test_safety_default():
    assert val([idea(safety="Just do it on the internet.")])[0]["safety"] == lab_ideas.IDEAS_SAFETY_DEFAULT
    assert val([idea(safety="")])[0]["safety"] == lab_ideas.IDEAS_SAFETY_DEFAULT
    assert val([idea(safety="Only on my own VMs.")])[0]["safety"] == "Only on my own VMs."
    assert val([idea(safety="Needs written permission.")])[0]["safety"].startswith("Needs")


def test_est_minutes_clamped():
    assert val([idea(est_minutes=30)])[0]["est_minutes"] == 8
    assert val([idea(est_minutes=1)])[0]["est_minutes"] == 3
    assert val([idea(est_minutes="x")])[0]["est_minutes"] == 5


def test_duplicates_and_missing_fields_dropped():
    out = val([idea(), idea(), idea(title="Other", setup="")])
    assert len(out) == 1


def test_scan_flags_unsafe_ideas():
    out = val([idea(lab_angle="Scan the school network with nmap and 8.8.8.8", setup="Use api key sk9f8a7b6c5d4e3f")])
    flags = " ".join(out[0]["flags"])
    assert "⚠️" in flags and "public IP" in flags
    assert "8.8.8.8" not in flags and "sk9f8a7b6c5d4e3f" not in flags


# --- formatting --------------------------------------------------------------------------
def test_format_ideas_html_escaped():
    out = lab_ideas.format_ideas(val([idea(title="A <b> & B")]))
    assert "A &lt;b&gt; &amp; B" in out and out.startswith("<b>🧪")
    assert "Shorts: #11" in out and "• What the flaw is" in out


def test_format_ideas_fits_telegram():
    many = [idea(title=f"Idea {i}", lab_angle="a" * 200, setup="s" * 160, news_hook="n" * 160,
                 talking_points=["p" * 90] * 7, safety="s" * 160) for i in range(40)]
    out = lab_ideas.format_ideas(many)
    assert len(out) <= 4096
    assert out.count("<b>") == out.count("</b>")


# --- week_shorts / prompt -------------------------------------------------------------------
@pytest.fixture()
def env(monkeypatch):
    tmp = tempfile.mkdtemp()
    cfg = config.Config(Path(tmp), copy.deepcopy(config.DEFAULTS),
                        {"OPENROUTER_API_KEY": "k", "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"})
    conn = db.connect(cfg)
    db.init(conn)
    yield cfg, conn
    conn.close()


def seed(conn, n=3, kind="regular", age_days=1):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    ids = []
    for i in range(n):
        url = f"https://example.com/{kind}{i}"
        conn.execute("INSERT INTO stories(url,title,source,summary,seen_at,used) VALUES(?,?,?,?,?,1)",
                     (url, f"Story {kind} {i}", "T", "Sum one. Sum two. Sum three.", ts))
        did = db.create_draft(conn, url, "published",
                              json.dumps({"description": "First sentence. Second sentence. Third one.",
                                          "source_title": f"Headline {kind} {i}"}), kind=kind)
        conn.execute("UPDATE drafts SET youtube_id=?, updated_at=? WHERE id=?", (f"yt{kind}{i}", ts, did))
        ids.append(did)
    conn.commit()
    return ids


def test_week_shorts(env):
    cfg, conn = env
    ids = seed(conn, 2)
    seed(conn, 1, kind="recap")
    out = lab_ideas.week_shorts(cfg, conn)
    assert sorted(s["id"] for s in out) == sorted(ids)
    assert out[0]["desc"] == "First sentence. Second sentence."
    assert out[0]["title"].startswith("Headline regular")
    assert lab_ideas.week_shorts(cfg, conn, now=datetime(2030, 1, 1, tzinfo=timezone.utc)) == []


def test_prompt_own_lab_only_and_inventory_scrubbed():
    cfg = config.Config(Path("/tmp/x"), copy.deepcopy(config.DEFAULTS), {})
    cfg.raw["lab"] = {"inventory": "Proxmox on T470, Kali VM, password is hunter2 at 8.8.8.8", "ideas": {"count": 4}}
    msgs = lab_ideas.prompt(cfg, [{"id": 5, "title": "T", "desc": "D"}])
    text = " ".join(m["content"] for m in msgs)
    assert "OWN lab" in text and "ONLY the provided Shorts" in text and "live website" in text
    assert "[5] T - D" in text and "up to 4 ideas" in text and "Proxmox on T470" in text
    assert "hunter2" not in text and "8.8.8.8" not in text


# --- run: telegram + idempotency ---------------------------------------------------------------
def good(ids=(1, 2, 3)):
    """Fixture LLM reply with short_ids remapped onto the seeded draft ids."""
    m = dict(zip((11, 12, 13), ids))
    d = copy.deepcopy(FIX["llm"])
    for it in d["ideas"]:
        it["short_ids"] = [m[i] for i in it["short_ids"]]
    return json.dumps(d)


GOOD = good()


def run_ideas(cfg, responses, **kw):
    tg = mock.Mock()
    with mock.patch.object(lab_ideas.pipeline, "_telegram", return_value=tg), \
            mock.patch.object(lab_ideas.writer, "chat", side_effect=responses) as chat:
        out = lab_ideas.run(cfg, **kw)
    return out, tg, chat


def test_run_sends_and_records_week(env):
    cfg, conn = env
    seed(conn, 3)
    out, tg, chat = run_ideas(cfg, [GOOD])
    assert out and tg.send_message.call_count == 1
    assert tg.send_message.call_args.args[0] == out
    assert chat.call_args.kwargs["temperature"] == 0.7
    assert db.kv_get(conn, lab_ideas.KV_WEEK) == recap.week_key(cfg)


def test_run_weekly_idempotent_and_force(env):
    cfg, conn = env
    seed(conn, 3)
    run_ideas(cfg, [GOOD])
    out, tg, chat = run_ideas(cfg, [GOOD])
    assert out is None and chat.call_count == 0 and tg.send_message.call_count == 0
    out, tg, chat = run_ideas(cfg, [GOOD], force=True)
    assert out and tg.send_message.call_count == 1


def test_run_zero_shorts_note_no_llm(env):
    cfg, conn = env
    out, tg, chat = run_ideas(cfg, [GOOD])
    assert "no published Shorts" in out and chat.call_count == 0
    assert tg.send_message.call_count == 1
    assert db.kv_get(conn, lab_ideas.KV_WEEK) is None


def test_run_retry_then_ok(env):
    cfg, conn = env
    seed(conn, 3)
    out, tg, chat = run_ideas(cfg, ["garbage", GOOD])
    assert chat.call_count == 2 and out


def test_run_retry_then_fail_sends_note_only(env):
    cfg, conn = env
    seed(conn, 3)
    out, tg, chat = run_ideas(cfg, ["garbage", '{"ideas": []}', GOOD])
    assert out is None and chat.call_count == 2
    assert tg.send_message.call_count == 1 and "failed" in tg.send_message.call_args.args[0]
    assert db.kv_get(conn, lab_ideas.KV_WEEK) is None


def test_run_disabled(env):
    cfg, conn = env
    cfg.raw["lab"] = {"ideas": {"enabled": False}}
    seed(conn, 3)
    out, tg, chat = run_ideas(cfg, [GOOD])
    assert out is None and chat.call_count == 0
    out, tg, chat = run_ideas(cfg, [GOOD], force=True)
    assert out


def test_run_secrets_not_sent_to_llm(env):
    cfg, conn = env
    ids = seed(conn, 1)
    conn.execute("UPDATE drafts SET data_json=? WHERE id=?",
                 (json.dumps({"description": "Leaked token is sk9f8a7b6c5d4e3f at 8.8.8.8.",
                              "source_title": "Leak"}), ids[0]))
    conn.commit()
    _, _, chat = run_ideas(cfg, [GOOD])
    sent = " ".join(m["content"] for m in chat.call_args.args[1])
    assert "sk9f8a7b6c5d4e3f" not in sent and "8.8.8.8" not in sent
