"""Find credentials: on the member's disk, and in the text of the traces themselves.

Five nets, each catching what the others miss:
  1. the real secret stores on this machine (env files, credential files, agent configs)
  2. provider key formats
  3. anything assigned to a password/token/key name or passed as an auth header
  4. connection strings with a password inside
  5. leftover random-looking tokens: not decided here, handed to the judge as candidates
"""
import glob
import json
import math
import os
import re
import secrets as _rand
import string
import urllib.parse
from collections import Counter

from .match import body_start

SECRET_NAME = re.compile(
    r"(?:PASSWORD|PASSWD|PWD|_PASS\b|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|SIGNING_?KEY|ENCRYPTION_?KEY|_KEY\b|^KEY$|CREDENTIAL|AUTHORIZATION|DSN|WEBHOOK)",
    re.I,
)
PLACEHOLDER = re.compile(
    r"^(?:x{3,}|\*{3,}|\.{3,}|<.*>|your[-_ ]?.*|change[-_ ]?me.*|example.*|placeholder.*|redacted.*|dummy.*|test(?:ing)?|none|null|true|false|undefined|string|number|secret|password|token|todo.*)$",
    re.I,
)
SAFE_CHARS = re.compile(r"^[A-Za-z0-9_\-+/=.~!@#%^&*:]+$")

# (rule name, regex, group holding the secret). Formats that are unambiguous on their own.
FORMATS = [
    ("anthropic", r"(?<![A-Za-z0-9])sk-ant-[a-z]+\d*-[A-Za-z0-9_\-]{20,}", 0),
    ("openai", r"(?<![A-Za-z0-9])sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}", 0),
    ("openrouter", r"(?<![A-Za-z0-9])sk-or-v1-[a-f0-9]{32,}", 0),
    ("github", r"(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36,}", 0),
    ("github-pat", r"github_pat_[A-Za-z0-9_]{40,}", 0),
    ("aws-key-id", r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])", 0),
    ("slack", r"xox[abprs]-[A-Za-z0-9\-]{10,}", 0),
    ("google", r"AIza[0-9A-Za-z_\-]{35}", 0),
    ("stripe", r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}", 0),
    ("gitlab", r"glpat-[A-Za-z0-9_\-]{20,}", 0),
    ("npm", r"npm_[A-Za-z0-9]{36}", 0),
    ("huggingface", r"hf_[A-Za-z0-9]{30,}", 0),
    ("resend", r"(?<![A-Za-z0-9])re_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}", 0),
    ("sendgrid", r"SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}", 0),
    ("digitalocean", r"dop_v1_[a-f0-9]{64}", 0),
    ("supabase", r"(?:sbp_[a-f0-9]{40}|sb_(?:secret|publishable)_[A-Za-z0-9_\-]{20,})", 0),
    ("exposure", r"exp_live_[A-Za-z0-9_\-]{16,}", 0),
    ("jwt", r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}", 0),
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[A-Za-z0-9+/=\s\\n]{40,}?-----END [A-Z ]*PRIVATE KEY-----", 0),
    ("bearer", r"(?i:bearer)\s+([A-Za-z0-9._\-+/=~]{20,})", 1),
    ("basic-auth", r"(?i:authorization:\s*basic)\s+([A-Za-z0-9+/=]{12,})", 1),
    ("url-password", r"[a-z][a-z0-9+.\-]{1,20}://[^/\s:@\"']{1,64}:([^@\s/\"']{6,})@[A-Za-z0-9.\-\[\]]", 1),
]
FORMATS = [(n, re.compile(r), g) for n, r, g in FORMATS]
FORMAT_HINT = re.compile(r"sk-|gh[pousr]_|github_pat_|AKIA|ASIA|xox[abprs]-|AIza|[sr]k_(?:live|test)_|glpat-|npm_|hf_|re_|SG\.|dop_v1_|sbp_|sb_|exp_live_|eyJ|PRIVATE KEY|[Bb]earer|BEARER|[Bb]asic|://")

# NAME=value, NAME: value, "name": "value", --name value
ASSIGN = re.compile(
    r"""(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9_.\-]{1,60})["']?\s*(=|:|\s)\s*["']?([^\s"'`,;<>(){}\[\]$\\]{8,200})"""
)
# names that contain "token"/"key" but hold counts, ids, dates or file names, never a credential
BENIGN_NAME = re.compile(r"(?i)tokens|tokeniz|token_?(?:id|count|speed|type|embd|limit|usage)|next\w*token|page_?token|expir|_at$|^(?:max|min|n|num)_|"
                         r"\.(?:py|sh|json|c|h|ts|js|go|rs|onnx|md|txt|db)$|key_?(?:id|name|path|file|word|board)|keys$|primary|foreign|public")
ASSIGN_HINT = re.compile(r"(?i)passw|pwd|secret|token|key|credential|authorization|dsn|webhook")

TOKEN = re.compile(r"[A-Za-z0-9+/_=\-]{24,200}")


def entropy(s: str) -> float:
    c = Counter(s)
    n = len(s)
    return -sum(v / n * math.log2(v / n) for v in c.values())


def plausible(value: str, strict: bool) -> bool:
    """Could this string be a credential? `strict` = sure enough to replace without asking the judge."""
    v = value
    if len(v) < 8 or PLACEHOLDER.match(v) or len(set(v)) < 5:
        return False
    if v.startswith(("/", "./", "~/", "http://", "https://", "process.env", "os.environ", "import.meta", "env.")):
        return False
    if not re.search(r"[A-Za-z]", v) or (v.isalpha() and len(v) < 10):
        return False
    if not strict:
        return True
    return bool(SAFE_CHARS.match(v) and re.search(r"\d", v) and len(v) >= 12 and entropy(v) >= 3.0)


def find_in_text(text: str):
    """Yield (value, rule, sure). Not sure = a candidate for the judge."""
    if len(text) < 12:
        return
    if FORMAT_HINT.search(text):
        for name, rx, g in FORMATS:
            for m in rx.finditer(text):
                v = m.group(g)
                if name == "openai" and not re.search(r"\d", v):      # risk-and-finding-community-...: a URL slug, not a key
                    continue
                if name == "url-password":
                    v = urllib.parse.unquote(v)
                    if not plausible(v, False):
                        continue
                yield v, name, True
    if ASSIGN_HINT.search(text):
        for m in ASSIGN.finditer(text):
            key, v = m.group(1), m.group(3).rstrip(".")
            if SECRET_NAME.search(key) and not BENIGN_NAME.search(key) and plausible(v, False):
                # sure only for a real assignment (= or :) of a value with no structure of its own
                # a bare "key"/"token" is as often a dict key, an S3 key or a page token as a credential: the judge decides
                sure = not re.fullmatch(r"(?i)key|keys|token|auth|credential|dsn|webhook", key) and m.group(2) != " " and not m.group(2).isspace() and plausible(v, True) and not re.match(r"-|\d+:|\d{4}-\d\d-\d\d|[\w.]+[:/]", v)
                yield v, "assigned:" + key[:40], sure


def unknown_tokens(text: str):
    """Random-looking tokens of no known harmless shape: the judge decides."""
    for m in TOKEN.finditer(text):
        t = m.group(0)
        lo = t.lower()
        if re.fullmatch(r"[0-9a-f\-]+", lo) or t.startswith(("toolu_", "msg_", "req_", "srvtoolu_", "call_", "chatcmpl", "resp_", "sha256", "sha512", "sha1-")):
            continue
        if t.count("/") >= 2 or t.count("-") >= 3 or t.count("_") >= 3 or not re.search(r"\d", t) or not re.search(r"[a-z]", t) or not re.search(r"[A-Z]", t):
            continue
        if re.search(r"[a-z]{9,}", t):               # 1920px-Harvard_University_logo: words, not a random token
            continue
        if entropy(t) >= 4.0 and not _b64_text(t):
            yield t, m.start(), m.end()


def _b64_text(t: str) -> bool:
    """Base64 of ordinary text is content, not a credential."""
    import base64
    try:
        raw = base64.b64decode(t[:len(t) // 4 * 4], validate=True)
    except ValueError:
        return False
    return len(raw) >= 12 and sum(32 <= b < 127 or b in (9, 10, 13) or b >= 0xC2 for b in raw) >= 0.95 * len(raw)


def fake_like(value: str) -> str:
    """A random stand-in of the same shape: same length, same character classes, same format prefix."""
    keep = body_start(value)
    hexy = bool(re.fullmatch(r"[0-9a-fA-F]+", value[keep:]))
    guard = [(m.start(), m.end()) for m in re.finditer(r"-----[A-Z ]+-----|\\n", value)]
    for _ in range(8):
        out = list(value)
        for i in range(keep, len(value)):
            if any(a <= i < b for a, b in guard):
                continue
            ch = value[i]
            if ch.isdigit():
                out[i] = _rand.choice(string.digits)
            elif ch.islower():
                out[i] = _rand.choice("abcdef" if hexy else string.ascii_lowercase)
            elif ch.isupper():
                out[i] = _rand.choice("ABCDEF" if hexy else string.ascii_uppercase)
        fake = "".join(out)
        if fake != value:
            return fake
    return value[:keep] + "".join(_rand.choice(string.ascii_letters) for _ in value[keep:])


def _env_pairs(text: str):
    for line in text.splitlines():
        m = re.match(r"""^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.\-]*)\s*[=:]\s*(.*?)\s*$""", line)
        if m:
            yield m.group(1), m.group(2).strip().strip("\"'")


def _walk_json(v, path=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _walk_json(x, k)
    elif isinstance(v, list):
        for x in v:
            yield from _walk_json(x, path)
    elif isinstance(v, str):
        yield path, v


def harvest_disk(home: str, project_dirs=()):
    """The member's real secrets, read from where they are stored. Returns [(key name, value, source file)].
    Values never leave this process except into the local ledger."""
    found = {}

    def add(name, value, src):
        value = value.strip()
        if re.match(r"^[a-z][a-z0-9+.\-]*://", value):
            try:
                pw = urllib.parse.urlsplit(value).password
            except ValueError:
                pw = None
            if pw and plausible(urllib.parse.unquote(pw), False):
                found.setdefault(urllib.parse.unquote(pw), (name + " (password in URL)", src))
            return
        named = bool(SECRET_NAME.search(name))
        fmt = any(rx.fullmatch(value) for _, rx, g in FORMATS if g == 0)
        if (named and plausible(value, False)) or fmt:
            found.setdefault(value, (name, src))

    def read(p, limit=400_000):
        try:
            if os.path.isfile(p) and os.path.getsize(p) <= limit:
                return open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            pass
        return None

    dirs = {home}
    for d in project_dirs:
        while d and d.startswith(home) and d not in dirs:
            dirs.add(d)
            d = os.path.dirname(d)
    for d in sorted(dirs):
        for pat in (".env", ".env.*", "*.env", ".dev.vars", "secrets.*", ".mcp.json", ".npmrc"):
            for p in glob.glob(os.path.join(d, pat)):
                if p.endswith((".example", ".sample", ".template", ".dist")):
                    continue
                t = read(p)
                if t is None:
                    continue
                if p.endswith(".json"):
                    try:
                        for k, v in _walk_json(json.loads(t)):
                            add(k, v, p)
                    except ValueError:
                        pass
                else:
                    for k, v in _env_pairs(t):
                        add(k, v, p)
    for rel in (".aws/credentials", ".netrc", ".pgpass", ".git-credentials", ".npmrc", ".pypirc", ".config/gh/hosts.yml",
                ".docker/config.json", ".claude.json", ".codex/auth.json", ".kube/config", ".config/exposure/token",
                ".anthropic.env", ".openrouter.env", ".bashrc", ".zshrc", ".zshenv", ".profile", ".bash_profile"):
        p = os.path.join(home, rel)
        t = read(p, 5_000_000)
        if t is None:
            continue
        if p.endswith(".json"):
            try:
                for k, v in _walk_json(json.loads(t)):
                    add(k, v, p)
            except ValueError:
                pass
            continue
        for k, v in _env_pairs(t):
            add(re.sub(r"^export\s+", "", k), v, p)
        for v, rule, sure in find_in_text(t):
            if sure:
                found.setdefault(v, (rule, p))
        if rel in (".netrc", ".pgpass", ".git-credentials", ".config/exposure/token"):
            for tok in re.findall(r"[^\s:@/]{8,}", t):
                if rel == ".config/exposure/token" or plausible(tok, True):
                    found.setdefault(tok, (os.path.basename(rel), p))
    for p in glob.glob(os.path.join(home, ".config", "*", "*")):
        b = os.path.basename(p).lower()
        if ("key" in b or "token" in b or "secret" in b) and not b.endswith((".pub", ".json", ".md")):
            t = read(p, 8192)
            if t and "\n" not in t.strip() and plausible(t.strip(), False):
                found.setdefault(t.strip(), ("file:" + os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p), p))
    for p in glob.glob(os.path.join(home, ".ssh", "*")):
        t = read(p, 20_000)
        if t and "PRIVATE KEY-----" in t:
            body = "".join(l for l in t.splitlines() if l and not l.startswith("-----"))
            for i in range(0, max(1, len(body) - 63), 64):      # each 64-char line of the key body
                if len(body[i:i + 64]) >= 40:
                    found.setdefault(body[i:i + 64], ("ssh private key " + os.path.basename(p), p))
    return [(name, value, src) for value, (name, src) in found.items()]


def demo():
    hits = {v: (r, s) for v, r, s in find_in_text('export OPENAI_API_KEY="sk-proj-' + "a1B2" * 12 + '"\nDATABASE_URL=postgres://app:Hunter2xx9!@db.internal:5432/x\nmax_tokens=128000 token: string api_key=config.apiKey\npassword: correcthorse')}
    assert any(v.startswith("sk-proj-") for v in hits) and "Hunter2xx9!" in hits, hits
    assert "128000" not in hits and "string" not in hits and "config.apiKey" not in hits
    assert hits["correcthorse"][1] is False          # plausible but not sure: goes to the judge
    f = fake_like("sk-ant-api03-Ab3dEf6hIj9kLmN2pQrS5tUv")
    assert f.startswith("sk-ant-api03-") and len(f) == 37 and f != "sk-ant-api03-Ab3dEf6hIj9kLmN2pQrS5tUv"
    assert not list(unknown_tokens("commit 3f2a9c1b7d4e5f60718293a4b5c6d7e8f9012345 and toolu_01TAdMfEcEd47vpX3J2RBebe"))
    assert list(unknown_tokens("value Zx9Kq2LmP0aVb7Nc4Td1Ye8Uf3Wg6Hh here"))
    print("secrets.py ok")


if __name__ == "__main__":
    demo()
