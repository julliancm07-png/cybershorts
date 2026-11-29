"""Lab walkthrough safety scan (pure): secrets, public hosts, contact data and "attacking someone else" talk.

Everything here works on plain text. Secret values are never returned: scan results carry `redact()`ed values
only, so a flag can go to Telegram without leaking what it found. Private lab addressing (RFC1918, CGNAT /
Tailscale, documentation ranges, .lan/.home.lan/.local names) is fine and never flagged.
"""
from __future__ import annotations

import ipaddress
import re

from . import alerts, recap_visuals

KINDS = ("password", "token", "public_ip", "domain", "email", "phone", "attack_other")
ALL = KINDS
SPAN_KINDS = tuple(k for k in KINDS if k != "attack_other")

SCRUB_REMINDER = ("Scrub the video before publishing: passwords, tokens, public IPs, domains, "
                  "emails, phone numbers and anything not in my own lab.")
SAFETY_LINE = ("Educational lab walkthrough, shown on my own lab systems. "
               "Only test systems you own or have written permission to test.")

_LABELS = {
    "password": "password", "token": "token/secret", "public_ip": "public IP", "domain": "public domain",
    "email": "email", "phone": "phone number", "attack_other": "possible attack on others",
}

_TLD_SET = frozenset(recap_visuals._TLDS.split("|"))
# in recap_visuals._TLDS for IOC detection, but in a lab transcript these are file names, not hosts
_FILE_TLDS = frozenset({"exe", "ps1", "bat", "dll", "py", "php", "zip", "mov", "sh"})
_PRIVATE_SUFFIXES = (".lan", ".home.lan", ".local", ".internal", ".home.arpa", ".localhost", ".test",
                     ".example", ".invalid")
_DOC_DOMAINS = ("example.com", "example.org", "example.net")


# --- helpers ------------------------------------------------------------------------

def redact(s) -> str:
    """First 2 characters + '…' (1 for short values): enough to find it, never the whole secret."""
    s = str(s or "")
    if not s:
        return ""
    return s[:2 if len(s) > 4 else 1] + "…"


def is_public_ip(s) -> bool:
    """True only for globally routable addresses. RFC1918, loopback, link-local, CGNAT (100.64/10, Tailscale)
    and documentation ranges are all non-global and pass as private lab addressing."""
    try:
        return bool(ipaddress.ip_address(str(s).strip().strip("[]")).is_global)
    except ValueError:
        return False


def is_public_domain(host, allowed=()) -> bool:
    h = re.sub(r"\s+dot\s+", ".", str(host or "").strip().lower(), flags=re.I).strip(".")
    if not h or "." not in h:
        return False
    for a in allowed or ():
        a = str(a or "").strip().lower().lstrip(".")
        if a and (h == a or h.endswith("." + a)):
            return False
    if any(h.endswith(sfx) for sfx in _PRIVATE_SUFFIXES) or h in _DOC_DOMAINS or h.endswith(
            tuple("." + d for d in _DOC_DOMAINS)):
        return False
    tld = h.rsplit(".", 1)[1]
    if tld not in _TLD_SET or tld in _FILE_TLDS:
        return False
    if re.fullmatch(r"[\d.]+", h):
        return False
    return True


# --- detectors ----------------------------------------------------------------------

_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DOMAIN = re.compile(
    r"(?<![\w@./-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.|\s+dot\s+))+(?:%s))(?![\w-])" % recap_visuals._TLDS,
    re.I)
_PASSWORD = re.compile(
    r"(?i)\b(?:password|passphrase|passcode|pass\s?word|pin)\b\s*(?:is|was|:|=)\s*[\"'`]?([^\s\"'`,;]{3,})")
_PW_STOP = frozenset("""the a an your my not set wrong correct required empty blank weak strong stored hashed
changed saved incorrect invalid too in on now here there that this it what long short simple default same
different visible hidden shown stored encrypted ok fine good bad secure insecure managed reused leaked
use make choose enter type reset change create manager vault policy
""".split())
_TOKEN_KW = re.compile(
    r"(?i)\b(?:api[ _-]?key|access[ _-]?key|secret(?: key)?|token|bearer|private key)\b\W{0,4}(?:is\s+)?"
    r"([A-Za-z0-9_\-+/=.]{8,})")
_TOKEN_SHAPES = [
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}"),
    re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])"),
    re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/=_-])"),
]
_PHONE = [
    re.compile(r"(?<![\w.:/-])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?![\w.-])"),
    re.compile(r"(?<![\w.:/-])\+\d[\d\s().-]{8,16}\d(?![\w.-])"),
]
_URL = re.compile(r"(?i)\b(?:https?|ftp)://\S+|\bwww\.\S+")

_VERBS = (r"hack(?:ing|ed|s)?|attack(?:ing|ed|s)?|exploit(?:ing|ed|s)?|breach(?:ing|ed)?|break(?:ing)? into|"
          r"crack(?:ing|ed)?|brute[ -]?forc\w*|ddos\w*|dos(?:ing)?|scan(?:ning|ned|s)?|pentest\w*|phish\w*|"
          r"compromis\w+|take(?:s|n)? down|sniff\w*|spy(?:ing)? on|steal\w*|pwn\w*|intercept\w*")
_TARGETS = (r"neighbou?r\w*|school\w*|college|universit\w+|work(?:place|'s)?|my job|my boss|my employer|employer|"
            r"public wi-?fi|public network|coffee shop|airport|hotel|someone else'?s|somebody else'?s|their|"
            r"my ex|ex-?(?:girlfriend|boyfriend)|without (?:any )?(?:permission|authori[sz]ation|consent)|"
            r"without (?:them|him|her) knowing|stranger\w*|a random|random (?:site|server|website|ip)")
_VERB_RX = re.compile(r"(?i)(?<![\w-])(%s)(?![\w-])" % _VERBS)
_TARGET_RX = re.compile(r"(?i)(?<![\w-])(%s)(?![\w-])" % _TARGETS)
_TOOLS = re.compile(r"(?i)(?<![\w-])(nmap|masscan|hydra|sqlmap|metasploit|msfconsole|nikto|gobuster|wpscan|"
                    r"hashcat|aircrack\w*|zenmap|ffuf|john|burp(?: suite)?)(?![\w-])")
_OWN = re.compile(
    r"(?i)\bmy (?:own |home |test )?(?:lab|vms?|virtual machines?|homelab|test machine|test environment)\b|"
    r"\bhome ?lab\b|\bown (?:lab|vms?|machines?|network|systems?)\b|\bmy own\b|metasploitable|dvwa|"
    r"tryhackme|hack ?the ?box|\bhtb\b|\bmy lab\b|\bvulnhub\b|\bwebgoat\b|\bjuice shop\b")
_NEGATED = re.compile(r"(?i)\b(?:never|don'?t|do not|shouldn'?t|should not|illegal|against the law|not legal|"
                      r"only with|make sure you have|get permission|with permission)\b")
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")


def _span_overlap(a, b) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _find(text: str, kinds, allowed) -> list[tuple[str, int, int, str]]:
    """All non-overlapping (kind, start, end, value) hits for the span-style kinds, in text order."""
    kinds = set(kinds)
    hits: list[tuple[str, int, int, str]] = []
    if "password" in kinds:
        for m in _PASSWORD.finditer(text):
            val = m.group(1).rstrip(".!?)")
            if len(val) >= 3 and val.lower() not in _PW_STOP:
                hits.append(("password", m.start(1), m.start(1) + len(val), val))
    if "token" in kinds:
        for m in _TOKEN_KW.finditer(text):
            val = m.group(1).rstrip(".")
            if len(val) >= 8 and re.search(r"\d", val) and re.search(r"[A-Za-z]", val):
                hits.append(("token", m.start(1), m.start(1) + len(val), val))
        for rx in _TOKEN_SHAPES:
            for m in rx.finditer(text):
                val = m.group(0)
                if rx is _TOKEN_SHAPES[-1] and not (re.search(r"\d", val) and re.search(r"[a-z]", val)
                                                    and re.search(r"[A-Z]", val)):
                    continue
                hits.append(("token", m.start(), m.end(), val))
        for rx in alerts._TOKENISH:
            for m in rx.finditer(text):
                if rx.groups == 2:
                    hits.append(("token", m.start(2), m.end(2), m.group(2)))
                else:
                    hits.append(("token", m.start(), m.end(), m.group(0)))
    if "email" in kinds:
        for m in _EMAIL.finditer(text):
            dom = m.group(0).rsplit("@", 1)[1]
            if is_public_domain(dom, allowed):
                hits.append(("email", m.start(), m.end(), m.group(0)))
    if "public_ip" in kinds:
        for m in _IPV4.finditer(text):
            if is_public_ip(m.group(0)):
                hits.append(("public_ip", m.start(), m.end(), m.group(0)))
        for m in _IPV6.finditer(text):
            if ":" in m.group(0) and is_public_ip(m.group(0)):
                hits.append(("public_ip", m.start(), m.end(), m.group(0)))
    if "domain" in kinds:
        for m in _DOMAIN.finditer(text):
            if is_public_domain(m.group(1), allowed):
                hits.append(("domain", m.start(1), m.end(1), m.group(1)))
    if "phone" in kinds:
        for rx in _PHONE:
            for m in rx.finditer(text):
                val = m.group(0)
                digits = re.sub(r"\D", "", val)
                if len(digits) < 10 or re.fullmatch(r"\d+(?:\.\d+){2,3}", val.strip()) or is_public_ip(val.strip()):
                    continue
                hits.append(("phone", m.start(), m.end(), val))
    hits.sort(key=lambda h: (h[1], -(h[2] - h[1])))
    out: list[tuple[str, int, int, str]] = []
    for h in hits:
        if any(_span_overlap(h[1:3], o[1:3]) for o in out):
            continue
        out.append(h)
    return out


def _attack_hits(text: str, allowed) -> list[str]:
    out = []
    for sent in _SENT.split(text or ""):
        if not sent.strip() or _OWN.search(sent) or _NEGATED.search(sent):
            continue
        v, t = _VERB_RX.search(sent), _TARGET_RX.search(sent)
        if v and t:
            out.append(f"{v.group(1).lower()} … {t.group(1).lower()}")
            continue
        tool = _TOOLS.search(sent)
        if tool and _find(sent, ("public_ip", "domain"), allowed):
            out.append(f"{tool.group(1).lower()} on a public host")
    return out


# --- public API ---------------------------------------------------------------------

def scan_text(text, *, allowed_domains=(), kinds=ALL) -> list[tuple[str, str]]:
    """[(kind, redacted)] for everything unsafe in `text`. Never returns a full secret."""
    text = str(text or "")
    kinds = tuple(kinds)
    out: list[tuple[str, str]] = []
    for kind, _a, _b, val in _find(text, [k for k in kinds if k in SPAN_KINDS], allowed_domains):
        out.append((kind, redact(val)))
    if "attack_other" in kinds:
        out.extend(("attack_other", s) for s in _attack_hits(text, allowed_domains))
    seen, uniq = set(), []
    for item in out:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


def scan_transcript(segments, cfg) -> list[dict]:
    """[{t, kind, text}] per flagged segment (t = segment start in seconds); `text` is redacted."""
    allowed = list(cfg.get("lab.allowed_domains", []) or [])
    out = []
    for seg in segments or []:
        try:
            t = float(seg.get("start", 0.0))
        except (TypeError, ValueError, AttributeError):
            t = 0.0
        for kind, text in scan_text(seg.get("text", ""), allowed_domains=allowed):
            out.append({"t": t, "kind": kind, "text": text})
    return out


def scrub_text(text, allowed_domains=(), repl: str = "[removed]") -> str:
    """`text` with secrets, public hosts, emails and phone numbers replaced: safe to send to an LLM."""
    text = str(text or "")
    hits = _find(text, SPAN_KINDS, allowed_domains)
    for _k, a, b, _v in reversed(hits):
        text = text[:a] + repl + text[b:]
    return text


def strip_hosts(text, allowed_domains=()) -> str:
    """Generated text without markup, URLs, emails, public IPs and public domains (removed, spaces tidied)."""
    text = re.sub(r"<[^<>]*>|[<>]", " ", str(text or ""))   # YouTube rejects < and > in titles/descriptions
    text = _URL.sub(" ", text)
    for _k, a, b, _v in reversed(_find(text, ("email", "public_ip", "domain", "token", "password"),
                                       allowed_domains)):
        text = text[:a] + " " + text[b:]
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return " ".join(text.split())


def _stamp(t) -> str:
    try:
        sec = max(0, int(float(t)))
    except (TypeError, ValueError):
        return ""
    return f"{sec // 60:02d}:{sec % 60:02d}"


def flag_lines(flags, limit: int = 6) -> list[str]:
    """Human lines '⚠️ 01:23 password: hu…' for flags (dicts or (kind, text) tuples), at most `limit`
    then '+N more'. Values are already redacted by the scan."""
    lines = []
    for f in flags or []:
        if isinstance(f, dict):
            kind, text, t = f.get("kind", ""), f.get("text", ""), f.get("t")
        else:
            kind, text = f[0], f[1]
            t = None
        stamp = _stamp(t) if t is not None else ""
        label = _LABELS.get(kind, str(kind))
        lines.append(f"⚠️ {stamp + ' ' if stamp else ''}{label}: {text}".strip())
    limit = max(0, int(limit))
    if len(lines) <= limit:
        return lines
    return lines[:limit] + [f"+{len(lines) - limit} more"]
