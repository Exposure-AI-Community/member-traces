"""Replace known sensitive strings everywhere, in every form.

One compiled trie-shaped regex holds every literal: each value, its encoded variants, and for secrets
every 12-character window of the random part ("fragments"), so a key cut by a line wrap or shown
truncated is still found. A fragment hit is grown left and right for as long as the text keeps
following the secret, and replaced by the same slice of the stand-in.
"""
import base64
import json
import math
import re
import urllib.parse

FRAG = 12        # window length for partial copies of a secret
MIN_BODY = 16    # no fragments for secrets whose random part is shorter than this

# Format prefixes shared by every key of a provider: never part of a fragment (they match documentation).
PREFIX = re.compile(
    r"(?:sk-ant-[a-z]+\d*-|sk-proj-|sk-svcacct-|sk-or-v1-|sk_live_|sk_test_|rk_live_|sk-|ghp_|gho_|ghs_|ghu_|ghr_|github_pat_"
    r"|AKIA|ASIA|xox[a-z]-|AIza|eyJ[A-Za-z0-9_\-]*\.|exp_live_|re_|hf_|npm_|glpat-|dop_v1_|sbp_|sb_[a-z]+_|SG\."
    r"|[A-Za-z]{2,12}[_\-])"
)


def body_start(value: str) -> int:
    m = PREFIX.match(value)
    return m.end() if m else 0


def trie_regex(words) -> str:
    """A regex matching any of `words`, longest match first, sharing prefixes (fast for thousands of literals)."""
    root = {}
    for w in words:
        node = root
        for ch in w:
            node = node.setdefault(ch, {})
        node[""] = True

    def emit(node):
        run = []                       # walk an unbranched stretch in a loop: a 3,000-char key must not recurse 3,000 deep
        while len(node) == 1 and "" not in node:
            (k, node), = node.items()
            run.append(re.escape(k))
        if run:
            return "".join(run) + emit(node)
        end = "" in node
        keys = [k for k in node if k]
        if not keys:
            return ""
        alts = [re.escape(k) + emit(node[k]) for k in sorted(keys)]
        if len(alts) == 1:
            body = alts[0] if not end else "(?:" + alts[0] + ")"
        else:
            body = "(?:" + "|".join(alts) + ")"
        return body + "?" if end else body

    return emit(root)


def b64_cores(raw: bytes, urlsafe=False):
    """The part of base64(secret) that is the same wherever the secret sits inside a bigger encoded blob."""
    enc = base64.urlsafe_b64encode if urlsafe else base64.b64encode
    out = []
    for k in range(3):
        e = enc(b"\0" * k + raw).decode().rstrip("=")
        out.append(e[math.ceil(8 * k / 6): (8 * (k + len(raw))) // 6])
    return out


def variants(value: str, surrogate: str):
    """(literal, replacement) for the encoded forms of a secret. Stand-in has the same length, so cores line up."""
    out = []
    pairs = [
        (json.dumps(value, ensure_ascii=False)[1:-1], json.dumps(surrogate, ensure_ascii=False)[1:-1]),
        (urllib.parse.quote(value, safe=""), urllib.parse.quote(surrogate, safe="")),
        (value.encode("utf-8").hex(), surrogate.encode("utf-8").hex()),
        (value.encode("utf-8").hex().upper(), surrogate.encode("utf-8").hex().upper()),
    ]
    for lit, rep in pairs:
        if lit != value and len(lit) >= 12:
            out.append((lit, rep))
    rv, rs = value.encode("utf-8"), surrogate.encode("utf-8")
    if len(rv) == len(rs) and len(rv) >= 12:
        for safe in (False, True):
            for lit, rep in zip(b64_cores(rv, safe), b64_cores(rs, safe)):
                if len(lit) >= 16:
                    out.append((lit, rep))
    return out


_RUN = re.compile(r"[A-Za-z0-9+/_=\-]{%d,}" % FRAG)
_RUN_OK = re.compile(r"[A-Za-z0-9+/_=\-]+")


WORDY = ("handle", "address", "other")


class Literals:
    """entries: [{"value", "surrogate", "kind"}]; kind "secret" also gets variants and fragments."""

    def __init__(self, entries):
        self.rep = {}      # literal -> replacement string
        self.frag = {}     # literal -> (value, surrogate, offset)
        self.wordy = set() # short word-like literals: matched as whole words only
        # longest values first, so a value that contains another wins its own literal
        for e in sorted(entries, key=lambda e: -len(e["value"])):
            v, s = e["value"], e["surrogate"]
            if not v or (v == s and "shown" not in e):
                continue
            self.rep.setdefault(v, e.get("shown", s))
            if e.get("kind") in WORDY:
                self.wordy.add(v)                # a handle or place is a whole word: "ender" is not in "render", the cut-off title "Hugging Fac" not in "Hugging Face"
            if e.get("kind") == "secret":
                for lit, rep in variants(v, s):
                    self.rep.setdefault(lit, rep)
                b = body_start(v)
                if len(v) - b >= MIN_BODY and len(v) == len(s):
                    for i in range(b, len(v) - FRAG + 1):
                        w = v[i:i + FRAG]
                        if w not in self.rep:
                            self.frag.setdefault(w, (v, s, i))
        # Fragments made of token characters are looked up by sliding a window over token runs (a set
        # lookup per position); putting 20,000 of them in the regex made it 3x slower on real traces.
        slow = [w for w in self.frag if not _RUN_OK.fullmatch(w)]
        words = list(self.rep) + slow
        self.rx = re.compile(trie_regex(words)) if words else None
        self.windows = any(_RUN_OK.fullmatch(w) for w in self.frag)

    def _hits(self, text):
        """(start, end, literal) of everything found, in text order."""
        hits, pos, wordy = [], 0, self.wordy
        while self.rx:
            m = self.rx.search(text, pos)
            if not m:
                break
            a, b, lit = m.start(), m.end(), m.group(0)
            if lit in wordy and ((a and text[a - 1].isalpha() and lit[0].isalpha()) or (b < len(text) and text[b].isalpha() and lit[-1].isalpha())):
                pos = a + 1                      # not a whole word: look again one character on, a real value may start inside it
                continue
            hits.append((a, b, lit))
            pos = b if b > a else a + 1
        if self.windows:
            frag, extra = self.frag, []
            for m in _RUN.finditer(text):
                run, base, i, last = m.group(0), m.start(), 0, len(m.group(0)) - FRAG
                while i <= last:
                    w = run[i:i + FRAG]
                    if w in frag:
                        extra.append((base + i, base + i + FRAG, w))
                        i += FRAG
                    else:
                        i += 1
            if extra:
                hits = sorted(hits + extra, key=lambda h: (h[0], h[2] not in self.rep))
        return hits

    def sub(self, text: str, hold=None):
        """(new text, number of replacements). With `hold` (a list), each replacement goes into the list and
        the text gets a marker \ue000<index>\ue001 instead, so a later pass cannot touch the stand-ins."""
        if len(text) < 4 or not (self.rx or self.windows):
            return text, 0
        out, pos, n = [], 0, 0
        for a, b, lit in self._hits(text):
            if a < pos or a == b:
                continue
            if lit in self.rep:
                rep = self.rep[lit]
            else:
                v, s, off = self.frag[lit]
                while b < len(text) and off + (b - a) < len(v) and text[b] == v[off + (b - a)]:
                    b += 1
                while a > pos and off > 0 and text[a - 1] == v[off - 1]:
                    a -= 1
                    off -= 1
                rep = s[off:off + (b - a)]
            out.append(text[pos:a])
            if hold is None:
                out.append(rep)
            else:
                out.append("\ue000%d\ue001" % len(hold))
                hold.append(rep)
            pos = b
            n += 1
        if not n:
            return text, 0
        out.append(text[pos:])
        return "".join(out), n


def demo():
    import os
    key = "sk-ant-api03-" + "Ab3dEf6hIj9kLmN2pQrS5tUvWx8yZ0aBcD"
    fake = "sk-ant-api03-" + "Zz9yXw8vUt7sRq6pOn5mLk4jIh3gFe2dCb"
    L = Literals([{"value": key, "surrogate": fake, "kind": "secret"}, {"value": "a@b.com", "surrogate": "u1@b.com", "kind": "email"}])
    assert L.sub("x " + key + " y")[0] == "x " + fake + " y"
    assert L.sub("mail a@b.com")[0] == "mail u1@b.com"
    cut = key[20:41]                                   # a truncated display from the middle
    got, n = L.sub("partial: " + cut + "...")
    assert n == 1 and cut not in got and fake[20:41] in got, got
    assert L.sub("docs say keys start with sk-ant-api03- always")[1] == 0     # the shared prefix is not a hit
    blob = base64.b64encode(os.urandom(7) + key.encode() + os.urandom(5)).decode()
    got, n = L.sub(blob)
    assert n >= 1 and key.encode() not in base64.b64decode(got + "=" * (-len(got) % 4)), "secret inside a base64 blob"
    assert L.sub(urllib.parse.quote("p@ss/w0rd+" + key, safe=""))[1] >= 1
    print("match.py ok")


if __name__ == "__main__":
    demo()
