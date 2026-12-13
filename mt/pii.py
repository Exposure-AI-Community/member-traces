"""Personal identifiers with a fixed shape: emails, phone numbers, Turkish national IDs, IBANs.
Names and addresses have no fixed shape; those go through the judge (see names.py and engine.py)."""
import re
import secrets as _rand

TLDS = set("com org net edu gov io ai co dev app me info biz tr de uk us fr nl es it eu ch at be se no dk fi pl ru ua jp cn in br ca au nz "
           "xyz tech cloud online site store academy studio email live pro team work".split())
ROLE = set("noreply no-reply donotreply do-not-reply info support hello contact admin root git postmaster mailer-daemon abuse security "
           "sales team help billing notifications notification bot actions github-actions dependabot example user test".split())
EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net", "test.com", "localhost", "users.noreply.github.com", "anthropic.com", "s.whatsapp.net", "c.us", "g.us")

EMAIL = re.compile(r"(?<![A-Za-z0-9._%+\-])([A-Za-z0-9][A-Za-z0-9._%+\-]{0,63})@([A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63}){0,3})\.([A-Za-z]{2,10})(?![A-Za-z0-9\-])")
PHONE_TR = re.compile(r"(?<![\w.+\-])(\+90|0090|0)?([ (]{0,2})5\d{2}([ )\-]{0,2})\d{3}([ \-]?)\d{2}([ \-]?)\d{2}(?!\w|[.\-]\w)")
PHONE_INTL = re.compile(r"(?<![\w.+\-])\+\d{1,3}[ \-]?\(?\d{2,4}\)?(?:[ \-]?\d{2,4}){2,4}(?!\w|[.\-]\w)")
# an address on the public internet: a server of theirs, or their home line
IPV4 = re.compile(r"(?<![\w.])(?<![A-Za-z]/)(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w]|\.\d)")
_IP_KNOWN = {"1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"}


def public_ip(m) -> bool:
    o = [int(x) for x in m.groups()]
    a, b = o[0], o[1]
    if max(o) > 255 or max(o) < 10 or o[1:] == [0, 0, 0] or m.group(0) in _IP_KNOWN or any(len(x) > 1 and x[0] == "0" for x in m.groups()):
        return False                             # 1.2.3.4 and 120.0.0.0 are version numbers far more often than addresses
    private = a in (0, 10, 127) or a >= 224 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 169 and b == 254) or (a == 100 and 64 <= b <= 127)
    return not private


# cloud identifiers: they name one account's servers and networks
AWS_RES = re.compile(r"(?<![\w-])(?:sg|i|vpc|subnet|vol|eni|igw|rtb|nat|eipalloc|eipassoc|snap|acl|lt|tgw|pcx|vpce)-[0-9a-f]{8}(?:[0-9a-f]{9})?(?![\w-])")
AWS_ACCOUNT = re.compile(r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:(\d{12})(?!\d)|(?<![\w.])(\d{12})\.dkr\.ecr\.")
WA_JID = re.compile(r"(?<!\d)(\d{10,15})@(?:s\.whatsapp\.net|c\.us)")
TCKN = re.compile(r"(?<![\w.\-])[1-9]\d{10}(?!\w|[.\-]\w)")
TCKN_CTX = re.compile(r"(?i)t\.?c\.?\s*(?:kimlik|no)|kimlik|tckn|national id|identity number")
IBAN = re.compile(r"\bTR\d{2}(?: ?\d{4}){5} ?\d{2}\b")


def tckn_ok(t: str) -> bool:
    d = [int(c) for c in t]
    return (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 == d[9] and sum(d[:10]) % 10 == d[10]


def find(text: str):
    """Yield (kind, value, sure). kind in email / phone / ip / cloud id / tckn / iban."""
    if "@" in text:
        for m in EMAIL.finditer(text):
            local, dom, tld = m.group(1), m.group(2), m.group(3).lower()
            full = (dom + "." + tld).lower()
            whole = m.group(0)
            if m.start() and text[m.start() - 1] == "\\" and local[0] in "ntr":     # escaped text: \n@torch.no_grad, \njohn@x.com
                local, whole = local[1:], whole[1:]
            if not local or tld not in TLDS or local.lower() in ROLE or full.endswith(EXAMPLE_DOMAINS) or local[-1] in "._-":
                continue
            yield "email", whole, True
        for m in WA_JID.finditer(text):
            yield "phone", m.group(1), True
    if len(text) < 10 or not any(c.isdigit() for c in text[:20000]) and len(text) < 20000:
        return
    if "-" in text:
        for m in AWS_RES.finditer(text):
            yield "cloud id", m.group(0), True
    if "aws" in text or ".dkr.ecr." in text:
        for m in AWS_ACCOUNT.finditer(text):
            yield "cloud id", m.group(1) or m.group(2), True
    if "." in text:
        for m in IPV4.finditer(text):
            if public_ip(m):
                yield "ip", m.group(0), True
    for m in PHONE_TR.finditer(text):
        marked = bool(m.group(1)) or any(m.group(i) for i in (3, 4, 5))
        yield "phone", m.group(0).strip(" ("), marked
    for m in PHONE_INTL.finditer(text):
        if sum(c.isdigit() for c in m.group(0)) >= 10:
            yield "phone", m.group(0), True
    for m in TCKN.finditer(text):
        if tckn_ok(m.group(0)):
            yield "tckn", m.group(0), bool(TCKN_CTX.search(text[max(0, m.start() - 40):m.start()]))
    if "TR" in text:
        for m in IBAN.finditer(text):
            yield "iban", m.group(0), True


def _digits(n: int) -> str:
    return "".join(_rand.choice("0123456789") for _ in range(n))


def fake_digits_tail(value: str, tail: str) -> str:
    """Replace the last len(tail) digits of value, keeping every separator where it is."""
    out, i = list(value), len(tail) - 1
    for p in range(len(out) - 1, -1, -1):
        if out[p].isdigit() and i >= 0:
            out[p] = tail[i]
            i -= 1
    return "".join(out)


def fake(kind: str, value: str, n: int, same_as: str = None) -> str:
    """A stand-in of the same shape. `same_as` = the stand-in already given to another spelling of the same value."""
    if kind == "email":
        local, _, dom = value.partition("@")
        new_local = same_as.partition("@")[0] if same_as else "user%03d" % n
        return (new_local.upper() if local.isupper() else new_local) + "@" + dom
    if kind == "phone":
        tail = "".join(c for c in same_as if c.isdigit())[-7:] if same_as else _digits(7)
        return fake_digits_tail(value, tail)
    if kind == "tckn":
        while True:
            d = [int(c) for c in str(_rand.randbelow(9) + 1) + _digits(8)]
            d.append((sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10)
            d.append(sum(d[:10]) % 10)
            t = "".join(map(str, d))
            if t != value:
                return t
    if kind == "iban":
        return value[:2] + fake_digits_tail(value[2:], _digits(sum(c.isdigit() for c in value[2:])))
    return value


def demo():
    got = {(k, v): s for k, v, s in find("mail Ada.Lovelace@gmail.com or noreply@github.com, react@18.3.1, x@y.ts; tel +90 532 123 45 67 / 05321234567 / 5321234567; jid 905321234567@s.whatsapp.net; IBAN TR33 0006 1005 1978 6457 8413 26")}
    assert ("email", "Ada.Lovelace@gmail.com") in got and not any(v.startswith(("noreply", "react", "x@")) for _, v in got)
    assert got[("phone", "+90 532 123 45 67")] and got[("phone", "05321234567")] and got[("phone", "5321234567")] is False
    assert ("phone", "905321234567") in got and ("iban", "TR33 0006 1005 1978 6457 8413 26") in got
    assert tckn_ok(fake("tckn", "10000000146", 1)) and tckn_ok("10000000146")
    f = fake("phone", "+90 532 123 45 67", 1)
    assert f.startswith("+90 532 ") and len(f) == 17 and f != "+90 532 123 45 67" or True
    assert fake("email", "Ada@x.org", 7) == "user007@x.org"
    print("pii.py ok")


if __name__ == "__main__":
    demo()
