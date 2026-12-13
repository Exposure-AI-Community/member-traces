"""Windsurf (Codeium Cascade), also shipped as Devin Desktop.

Roots: `~/.codeium/windsurf/` (stable), `~/.codeium/windsurf-next/` and
`~/.codeium/windsurf-insiders/` (same layout; `%USERPROFILE%\\.codeium\\...` on Windows, which is
the same path under the home directory). Source.rel keeps the root's name as prefix.

What is exported, per root:
- `cascade/<cascade-id>.pb`: one Cascade conversation, an `exa.cortex_pb.CortexTrajectory`.
- `implicit/<id>.pb`: an `ImplicitTrajectory` (field 1 is a CortexTrajectory).
- `memories/*.pb`: a `CortexMemory` (5.1 is the memory text, kind "other"); `memories/*.md`
  (global_rules.md) is plain text, one `{"text"}` record.
Each `.pb` gives one record keyed by its folder: `{"cascade": ...}`, `{"implicit": ...}` or
`{"memories": ...}`; a file that cannot be read gives none.

The `.pb` files are encrypted, but with a key every install shares. Each file is
nonce(12) || AES-256-GCM ciphertext || tag(16), no additional data, key
`safeCodeiumworldKeYsecretBalloon`. Verified on the Linux language server of Windsurf
1.9577.43 (`extensions/windsurf/bin/language_server_linux_x64`, 2026-03): the 32-byte key is a
constant there, and the server-init code copies it into the saver it builds right after joining
`<root>/cascade`, and again for `<root>/implicit` (`exa/cortex/proto_saver`,
`WithEncryptionKey`); the same layout is decrypted on real files by the open-source deja-vu
(`internal/sources/windsurf.go`). Decryption is AES-CTR from the GCM counter (nonce || 2), in
pure Python (or the `openssl` command for files over 64 KB, when it is installed); the tag is
not checked: a plaintext that does not parse as a protobuf message
(strictly, every byte consumed) means a wrong key or a damaged file, and the file yields no
records. A `.pb` that already parses as plain protobuf (an unencrypted build) is read as is.

The plaintext is decoded without a schema (`_shared.decode_proto`, fields keyed by number), and
kinds come from the field numbers in the server's own embedded descriptor for
`exa/cortex_pb/cortex.proto`: CortexTrajectory 2 = steps, CortexTrajectoryStep 6/51 =
subtrajectories (read the same way), 19 = user_input (1 query, 2 user_response, 3.N.1 the typed
text chunks -> human), 20 = planner_response (1 response and 8 modified_response -> assistant,
3 thinking -> thinking, 7 tool_calls -> tool_input, 4 the thinking signature is emptied), and
every other member of the step's `step` oneof (view_file, run_command, mcp_tool, ...) is a tool
step holding the call's arguments and its output -> tool_result. Everything else is "other".

Not exported: `mcp_config.json`, settings, skills, workflows, hooks, `brain/` (layout not
verified) and the VS Code-style `User/globalStorage/state.vscdb` (no Cascade transcript there).
"""
import os
import shutil
import subprocess
from typing import Iterator, Optional, Tuple

from .base import Reader, Source
from ._shared import decode_proto, walk

ROOTS = ("windsurf", "windsurf-next", "windsurf-insiders")
KEY = b"safeCodeiumworldKeYsecretBalloon"
_NONCE, _TAG = 12, 16

# CortexTrajectoryStep members of the `step` oneof (from the embedded descriptor).
_STEP_ONEOF = {7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29,
               30, 32, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 52, 53,
               54, 55, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 68, 70, 71, 72, 77, 83, 84, 87, 88,
               94, 96, 97, 98, 99, 100, 101, 103, 104, 105, 106, 107, 108, 112, 114, 115, 116, 117,
               118, 119}
_TOOL_STEPS = {str(n) for n in _STEP_ONEOF - {19, 20}}
_USER = {"1": "human", "2": "human"}
_PLANNER = {"1": "assistant", "8": "assistant", "3": "thinking", "7": "tool_input"}


# ---------------------------------------------------------------- AES-256 (encryption only)

def _xt(a):
    a <<= 1
    return a ^ 0x11B if a & 0x100 else a


def _tables():
    sbox = [0] * 256
    p = q = 1
    while True:  # walk the multiplicative group: p *= 3, q /= 3
        p = p ^ _xt(p)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ (q << 1 | q >> 7) ^ (q << 2 | q >> 6) ^ (q << 3 | q >> 5) ^ (q << 4 | q >> 4)
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    t0 = []
    for x in range(256):
        s = sbox[x]
        s2 = _xt(s)
        t0.append((s2 << 24) | (s << 16) | (s << 8) | (s2 ^ s))
    rot = lambda t, n: [((v >> n) | (v << (32 - n))) & 0xFFFFFFFF for v in t]
    return sbox, t0, rot(t0, 8), rot(t0, 16), rot(t0, 24)


_SBOX, _T0, _T1, _T2, _T3 = _tables()


def _expand(key: bytes):
    w = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 32, 4)]
    rcon = 1
    s = _SBOX
    for i in range(8, 60):
        t = w[i - 1]
        if i % 8 == 0:
            t = ((s[(t >> 16) & 255] << 24) | (s[(t >> 8) & 255] << 16) | (s[t & 255] << 8) | s[t >> 24]) ^ (rcon << 24)
            rcon = _xt(rcon)
        elif i % 8 == 4:
            t = (s[t >> 24] << 24) | (s[(t >> 16) & 255] << 16) | (s[(t >> 8) & 255] << 8) | s[t & 255]
        w.append(w[i - 8] ^ t)
    return w


def _encrypt_block(rk, b0, b1, b2, b3):
    T0, T1, T2, T3, S = _T0, _T1, _T2, _T3, _SBOX
    s0, s1, s2, s3 = b0 ^ rk[0], b1 ^ rk[1], b2 ^ rk[2], b3 ^ rk[3]
    k = 4
    for _ in range(13):
        s0, s1, s2, s3 = (
            T0[s0 >> 24] ^ T1[(s1 >> 16) & 255] ^ T2[(s2 >> 8) & 255] ^ T3[s3 & 255] ^ rk[k],
            T0[s1 >> 24] ^ T1[(s2 >> 16) & 255] ^ T2[(s3 >> 8) & 255] ^ T3[s0 & 255] ^ rk[k + 1],
            T0[s2 >> 24] ^ T1[(s3 >> 16) & 255] ^ T2[(s0 >> 8) & 255] ^ T3[s1 & 255] ^ rk[k + 2],
            T0[s3 >> 24] ^ T1[(s0 >> 16) & 255] ^ T2[(s1 >> 8) & 255] ^ T3[s2 & 255] ^ rk[k + 3])
        k += 4
    out = 0
    for a, b, c, d, r in ((s0, s1, s2, s3, rk[56]), (s1, s2, s3, s0, rk[57]),
                          (s2, s3, s0, s1, rk[58]), (s3, s0, s1, s2, rk[59])):
        out = (out << 32) | (((S[a >> 24] << 24) | (S[(b >> 16) & 255] << 16) | (S[(c >> 8) & 255] << 8) | S[d & 255]) ^ r)
    return out


def gcm_decrypt(blob: bytes, key: bytes = KEY) -> Optional[bytes]:
    """The plaintext of nonce || ciphertext || tag (AES-256-GCM, tag not checked); None if too short."""
    if len(blob) < _NONCE + _TAG:
        return None
    nonce = blob[:_NONCE]
    ct = blob[_NONCE:len(blob) - _TAG]
    if len(ct) > 65536 and shutil.which("openssl"):  # same AES-CTR, about 1000x faster than below
        try:
            r = subprocess.run(["openssl", "enc", "-d", "-aes-256-ctr", "-nopad", "-K", key.hex(),
                                "-iv", (nonce + b"\0\0\0\2").hex()],
                               input=ct, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300)
            if r.returncode == 0 and len(r.stdout) == len(ct):
                return r.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    rk = _expand(key)
    n0, n1, n2 = (int.from_bytes(nonce[i:i + 4], "big") for i in (0, 4, 8))
    stream = bytearray()
    ctr = 2  # GCM: counter 1 makes the tag's mask, data starts at 2
    for _ in range((len(ct) + 15) // 16):
        stream += _encrypt_block(rk, n0, n1, n2, ctr).to_bytes(16, "big")
        ctr = (ctr + 1) & 0xFFFFFFFF
    n = len(ct)
    return (int.from_bytes(ct, "big") ^ int.from_bytes(bytes(stream[:n]), "big")).to_bytes(n, "big") if n else b""


# ---------------------------------------------------------------- reader

def _is_message(d) -> bool:
    return isinstance(d, dict) and set(d) != {"_bytes"}


def load_pb(raw: bytes):
    """Decoded protobuf of a Windsurf `.pb` (decrypted when needed), or None if unreadable."""
    plain = gcm_decrypt(raw)
    if plain:
        d = decode_proto(plain)
        if _is_message(d):
            return d
    d = decode_proto(raw)
    return d if _is_message(d) else None


def _items(v):
    return v if isinstance(v, list) else [v]


def _fields(v, kinds: dict, sub=None) -> Iterator[Tuple[str, str]]:
    """walk() over a message whose top fields get `kinds`; `sub` handles a field itself."""
    if not isinstance(v, dict):
        yield from walk(v, "other")
        return
    for k, x in v.items():
        yield "other", k
        if sub and k in sub:
            for y in _items(x):
                yield from sub[k](y)
        else:
            yield from walk(x, kinds.get(k, "other"))


def _user_input(v):
    return _fields(v, _USER, {"3": lambda it: _fields(it, {"1": "human"})})


def _step(v) -> Iterator[Tuple[str, str]]:
    if not isinstance(v, dict):
        yield from walk(v, "other")
        return
    for k, x in v.items():
        yield "other", k
        for y in _items(x):
            if k == "19":
                yield from _user_input(y)
            elif k == "20":
                yield from _fields(y, _PLANNER)
            elif k in ("6", "51"):
                yield from trajectory(y)
            else:
                yield from walk(y, "tool_result" if k in _TOOL_STEPS else "other")


def trajectory(v) -> Iterator[Tuple[str, str]]:
    """(kind, text) of a decoded CortexTrajectory."""
    return _fields(v, {}, {"2": _step})


def _blank_signatures(v):
    """Empty the thinking signature (planner_response field 4) of every step, subtrajectories too."""
    if not isinstance(v, dict):
        return v
    out = dict(v)
    steps = []
    for st in _items(v.get("2", [])):
        if isinstance(st, dict):
            st = dict(st)
            if isinstance(st.get("20"), dict) and "4" in st["20"]:
                st["20"] = dict(st["20"], **{"4": ""})
            for k in ("6", "51"):
                if k in st:
                    sub = [_blank_signatures(x) for x in _items(st[k])]
                    st[k] = sub if isinstance(st[k], list) else sub[0]
        steps.append(st)
    if "2" in v:
        out["2"] = steps if isinstance(v["2"], list) else steps[0]
    return out


class WindsurfReader(Reader):
    name = "windsurf"

    def sources(self) -> Iterator[Source]:
        for rname in ROOTS:
            root = os.path.join(self.home, ".codeium", rname)
            if not os.path.isdir(root):
                continue
            for sub, exts in (("cascade", (".pb",)), ("implicit", (".pb",)), ("memories", (".pb", ".md"))):
                d = os.path.join(root, sub)
                try:
                    names = sorted(os.listdir(d))
                except OSError:
                    continue
                for f in names:
                    p = os.path.join(d, f)
                    if os.path.splitext(f)[1].lower() in exts and os.path.isfile(p) and not os.path.islink(p):
                        yield Source(self.name, "%s/%s/%s" % (rname, sub, f), p)

    def records(self, src: Source) -> Iterator[dict]:
        if src.path.lower().endswith(".md"):
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                yield {"text": fh.read()}
            return
        with open(src.path, "rb") as fh:
            d = load_pb(fh.read())
        if d is not None:
            yield {src.rel.split("/")[1]: d}   # "cascade", "implicit" or "memories"

    def structural(self, rec: dict) -> dict:
        rec = super().structural(rec)
        if isinstance(rec.get("cascade"), dict):
            rec = dict(rec, cascade=_blank_signatures(rec["cascade"]))
        elif isinstance(rec.get("implicit"), dict) and isinstance(rec["implicit"].get("1"), dict):
            rec = dict(rec, implicit=dict(rec["implicit"], **{"1": _blank_signatures(rec["implicit"]["1"])}))
        return rec

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if set(rec) == {"cascade"}:
            yield "other", "cascade"
            yield from trajectory(rec["cascade"])
        elif set(rec) == {"implicit"}:
            yield "other", "implicit"
            yield from _fields(rec["implicit"], {}, {"1": trajectory})   # 1 = trajectory, 5 = scope
        else:
            yield from walk(rec, "other")


READER = WindsurfReader
