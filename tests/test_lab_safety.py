"""Lab safety scan: each kind positive and negative, private addressing, suppression, redaction."""
import pytest

from cybershorts import lab_safety as ls


def kinds(text, **kw):
    return [k for k, _ in ls.scan_text(text, **kw)]


# --- positives: one per kind ---------------------------------------------------------
@pytest.mark.parametrize("kind,text", [
    ("password", "and the password is hunter2 so log in"),
    ("password", "the root passphrase: correcthorse9"),
    ("password", "PIN = 482913"),
    ("token", "my api key is sk9f8a7b6c5d4e3f"),
    ("token", "the bearer token a1b2c3d4e5f6g7h8"),
    ("token", "AWS key AKIAIOSFODNN7EXAMPLE here"),
    ("token", "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3"),
    ("token", "xoxb-1234567890-abcdefghij"),
    ("token", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fw"),
    ("token", "hash 5d41402abc4b2a76b9719d911017c5925d41402abc4b2a76b9719d911017c592"),
    ("token", "blob Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZkdISUpLTE1OT1BRUlNU done"),
    ("public_ip", "connect to 8.8.8.8 now"),
    ("public_ip", "ssh to 203.1.113.7"),
    ("public_ip", "ipv6 2606:4700:4700::1111 answers"),
    ("domain", "browse to nextcloud.mycompany.com"),
    ("domain", "open evil dot org in the browser"),
    ("email", "mail me at jules@gmail.com"),
    ("phone", "call 207-555-0142 tomorrow"),
    ("phone", "or (207) 555 0142"),
    ("phone", "international +44 20 7946 0958"),
    ("attack_other", "let's hack my neighbor's wifi"),
    ("attack_other", "I scanned the school network last week"),
    ("attack_other", "brute force the login at work"),
    ("attack_other", "run nmap against 8.8.4.4"),
    ("attack_other", "sqlmap on shop.victim.com"),
    ("attack_other", "scan it without permission"),
])
def test_positive(kind, text):
    assert kind in kinds(text), (kind, text)


# --- negatives -----------------------------------------------------------------------
@pytest.mark.parametrize("kind,text", [
    ("password", "enter your password in the box"),
    ("password", "the password is required"),
    ("password", "a strong password: use a manager"),
    ("token", "the token authentication works"),
    ("token", "an api key is stored in vault"),
    ("token", "version 1.2.3 build abcdefghijklmnopqrstuvwxyzabcdef"),
    ("public_ip", "version 10.0.19045.1 shipped"),
    ("public_ip", "mask 255.255.255.0"),
    ("domain", "run script.py and setup.exe"),
    ("domain", "edit notes.zip"),
    ("email", "mail me at jules@proxmox.home.lan"),
    ("phone", "the file is 1.2.3.4567 bytes"),
    ("phone", "at 12:30:45 it ran"),
    ("attack_other", "never scan your neighbor's network"),
    ("attack_other", "I scanned the school network" + " in my lab"),
    ("attack_other", "run nmap against 192.168.1.20"),
])
def test_negative(kind, text):
    assert kind not in kinds(text), (kind, text)


# --- addressing ------------------------------------------------------------------------
@pytest.mark.parametrize("ip", ["10.0.0.5", "172.16.4.9", "172.31.255.1", "192.168.1.10", "127.0.0.1",
                                "169.254.10.1", "100.64.0.1", "100.101.102.103", "100.127.255.254",
                                "192.0.2.10", "198.51.100.7", "203.0.113.9", "fd00::1", "fe80::1"])
def test_private_ips_pass(ip):
    assert not ls.is_public_ip(ip)
    assert "public_ip" not in kinds(f"the host is {ip} today")


@pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "100.128.0.1", "172.32.0.1", "2606:4700:4700::1111"])
def test_public_ips_flag(ip):
    assert ls.is_public_ip(ip)


def test_is_public_ip_garbage():
    assert not ls.is_public_ip("not an ip")
    assert not ls.is_public_ip("300.1.1.1")


@pytest.mark.parametrize("host", ["pve.home.lan", "nas.lan", "printer.local", "x.internal", "example.com",
                                  "a.example.org", "run.py", "localhost", "foo"])
def test_private_domains_pass(host):
    assert not ls.is_public_domain(host)


def test_public_domain_and_allowlist():
    assert ls.is_public_domain("cloud.mycompany.com")
    assert not ls.is_public_domain("cloud.mycompany.com", ["mycompany.com"])
    assert not ls.is_public_domain("mycompany.com", ["mycompany.com"])
    assert "domain" not in kinds("see cloud.mycompany.com", allowed_domains=["mycompany.com"])
    assert "domain" in kinds("see cloud.other.com", allowed_domains=["mycompany.com"])


def test_allowed_domain_email():
    assert "email" not in kinds("me@mycompany.com", allowed_domains=["mycompany.com"])


# --- suppression -----------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "in my lab I hack the neighbor VM",
    "I scan the school network in my own lab",
    "exploit the Metasploitable box",
    "attack DVWA from Kali",
    "hack the box machine at work",
    "TryHackMe room: brute force the login at work",
    "I use nmap on 8.8.8.8 in my VM",
])
def test_attack_suppressed(text):
    assert "attack_other" not in kinds(text)


# --- redaction ---------------------------------------------------------------------------
def test_redact():
    assert ls.redact("hunter2") == "hu…"
    assert ls.redact("abc") == "a…"
    assert ls.redact("") == ""


def test_scan_never_returns_full_secret():
    text = ("password is hunter2 and token is sk9f8a7b6c5d4e3f and me@gmail.com and 8.8.8.8 and "
            "AKIAIOSFODNN7EXAMPLE and 207-555-0142 and corp.example.net")
    flat = repr(ls.scan_text(text))
    for secret in ("hunter2", "sk9f8a7b6c5d4e3f", "me@gmail.com", "8.8.8.8", "AKIAIOSFODNN7EXAMPLE", "207-555-0142"):
        assert secret not in flat


def test_scrub_text_removes_values():
    out = ls.scrub_text("the password is hunter2, mail me@gmail.com or ping 8.8.8.8 on 10.0.0.5")
    assert "hunter2" not in out and "gmail" not in out and "8.8.8.8" not in out
    assert "10.0.0.5" in out


def test_strip_hosts():
    out = ls.strip_hosts("Visit https://evil.com/x and mail me@gmail.com, scan 8.8.8.8 on pve.home.lan.")
    assert "evil" not in out and "gmail" not in out and "8.8.8.8" not in out
    assert "pve.home.lan" in out


def test_kinds_filter():
    t = "password is hunter2 at 8.8.8.8"
    assert kinds(t, kinds=("public_ip",)) == ["public_ip"]
    assert kinds(t, kinds=("password",)) == ["password"]


def test_scan_transcript_and_lines():
    class Cfg:
        def get(self, k, d=None):
            return {"lab.allowed_domains": ["ok.com"]}.get(k, d)

    segs = [{"start": 5.0, "end": 9.0, "text": "nothing here"},
            {"start": 83.2, "end": 90.0, "text": "the password is hunter2 and see ok.com or bad.org"}]
    flags = ls.scan_transcript(segs, Cfg())
    assert {f["kind"] for f in flags} == {"password", "domain"}
    assert all(f["t"] == 83.2 for f in flags)
    lines = ls.flag_lines(flags)
    assert lines[0].startswith("⚠️ 01:23 ")
    assert not any("hunter2" in x for x in lines)


def test_flag_lines_limit():
    flags = [{"t": i, "kind": "domain", "text": "ab…"} for i in range(9)]
    lines = ls.flag_lines(flags, 6)
    assert len(lines) == 7 and lines[-1] == "+3 more"
    assert ls.flag_lines([], 6) == []
    assert ls.flag_lines([("public_ip", "8.…")])[0].startswith("⚠️ public IP")


def test_constants():
    assert "http" not in ls.SAFETY_LINE and "own" in ls.SAFETY_LINE
    assert "Scrub" in ls.SCRUB_REMINDER
