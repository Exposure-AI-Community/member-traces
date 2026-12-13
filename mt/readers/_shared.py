"""Helpers shared by the Codex, Gemini CLI and Antigravity readers (no READER here).

- `sqlite_rows`: read a SQLite store from a private copy, never the live file.
- `decode_proto`: schema-less protobuf wire-format decoder that keeps every readable string.
- `parse_pbtxt`: protobuf text-format parser.
- `walk`: yield (kind, string) for every key and string leaf of a value, all with one kind.
"""
import json
import os
import shutil
import sqlite3
import tempfile
from functools import lru_cache
from typing import Iterator, List, Optional, Tuple


def walk(v, kind: str = "other") -> Iterator[Tuple[str, str]]:
    if isinstance(v, str):
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from walk(x, kind)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from walk(x, kind)


_WALK_SKIP = {"node_modules", "venv", "site-packages", "__pycache__", "target", "vendor", "Library", "AppData"}


@lru_cache(maxsize=4)
def project_marks(home: str, depth: int = 6):
    """One walk of the home folder for the agents that keep history inside each project (Aider, Crush):
    [(folder, name)] for every entry named `.aider*` or `.crush`. Dot-folders, dependency folders and
    symlinks are not entered. Cached: every such reader shares the one walk."""
    out, stack = [], [(os.path.abspath(home), 0)]
    while stack:
        d, n = stack.pop()
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if e.name.startswith(".aider") or e.name == ".crush":
                out.append((d, e.name))
            elif n < depth and not e.name.startswith(".") and e.name not in _WALK_SKIP:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append((e.path, n + 1))
                except OSError:
                    pass
    return sorted(out)


def maybe_json(v):
    """Parse a TEXT column that holds a JSON object/array; leave anything else alone."""
    if isinstance(v, str) and v[:1] in ("{", "["):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def sqlite_rows(path: str, tables: Optional[List[str]] = None, blob=None) -> Iterator[Tuple[str, dict]]:
    """(table, {column: value}) for every row of `tables` (default: every ordinary table).

    The database and its -wal/-shm files are copied to a temporary directory first, so a
    running app's lock cannot block us and nothing we do can touch the original. `blob`
    converts bytes values (default: a size note); TEXT JSON columns are parsed.
    """
    with tempfile.TemporaryDirectory(prefix="mt-sqlite-") as tmp:
        dst = os.path.join(tmp, "db.sqlite")
        try:
            shutil.copyfile(path, dst)
            for suf in ("-wal", "-shm"):
                if os.path.exists(path + suf):
                    shutil.copyfile(path + suf, dst + suf)
        except OSError:
            return
        con = None
        try:
            # Not ?mode=ro: the copy is ours, and SQLite needs write access to fold a WAL in.
            con = sqlite3.connect(dst)
            con.text_factory = lambda b: b.decode("utf-8", "replace")
            names = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for t in names:
                if tables is not None and t not in tables:
                    continue
                cur = con.execute('SELECT * FROM "%s"' % t.replace('"', '""'))
                cols = [d[0] for d in cur.description]
                for row in cur:
                    out = {}
                    for c, v in zip(cols, row):
                        if isinstance(v, bytes):
                            v = blob(v) if blob else {"_bytes": len(v)}
                        out[c] = maybe_json(v)
                    yield t, out
        except sqlite3.DatabaseError as e:
            yield "_error", {"error": str(e)}
        finally:
            if con is not None:
                con.close()


# ---------------------------------------------------------------- protobuf wire format

def _varint(b: bytes, i: int) -> Tuple[int, int]:
    n = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("bad varint")
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return n, i


def _text(b: bytes) -> Optional[str]:
    try:
        s = b.decode("utf-8")
    except UnicodeDecodeError:
        return None
    bad = sum(1 for ch in s if ord(ch) < 32 and ch not in "\t\n\r")
    return s if bad == 0 else None


def _message(b: bytes, depth: int) -> Optional[dict]:
    """Decode `b` as a protobuf message; None if it is not one (strictly, every byte consumed)."""
    if depth > 40 or not b:
        return None
    out = {}
    i = 0
    try:
        while i < len(b):
            key, i = _varint(b, i)
            field, wt = key >> 3, key & 7
            if field == 0:
                return None
            if wt == 0:
                v, i = _varint(b, i)
            elif wt == 1:
                if i + 8 > len(b):
                    return None
                v = int.from_bytes(b[i:i + 8], "little")
                i += 8
            elif wt == 5:
                if i + 4 > len(b):
                    return None
                v = int.from_bytes(b[i:i + 4], "little")
                i += 4
            elif wt == 2:
                n, i = _varint(b, i)
                if i + n > len(b):
                    return None
                v = _payload(b[i:i + n], depth + 1)
                i += n
            else:
                return None
            out.setdefault(str(field), []).append(v)
    except ValueError:
        return None
    return {k: (v[0] if len(v) == 1 else v) for k, v in out.items()}


def _payload(b: bytes, depth: int):
    """A length-delimited field: a string, a nested message, or opaque bytes."""
    # Readable text wins over a nested parse: plain ASCII often also parses as a message, while
    # a real nested message almost always holds a control byte (a tag or a length below 0x20).
    s = _text(b)
    if s is not None:
        return s
    m = _message(b, depth)
    if m is not None:
        return m
    return {"_bytes": len(b)}


def decode_proto(b: bytes):
    """Best-effort decode of a serialized protobuf without its schema.

    Returns nested dicts keyed by field number ("1", "2", ...). Repeated fields become lists.
    Varints and fixed-width numbers stay ints (signed/float/double cannot be told apart);
    length-delimited fields become a UTF-8 string, a nested message, or {"_bytes": n}.
    """
    m = _message(b, 0)
    if m is not None:
        return m
    s = _text(b)
    return s if s is not None else {"_bytes": len(b)}


# ---------------------------------------------------------------- protobuf text format

_ESC = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "a": "\a", "b": "\b", "f": "\f", "v": "\v", "?": "?"}


def _string(s: str, i: int) -> Tuple[str, int]:
    q = s[i]
    i += 1
    buf = bytearray()
    while i < len(s) and s[i] != q:
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            d = s[i + 1]
            if d in "01234567":
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                buf.append(int(s[i + 1:j], 8) & 0xFF)
                i = j
                continue
            if d == "x":
                j = i + 2
                while j < len(s) and j < i + 4 and s[j] in "0123456789abcdefABCDEF":
                    j += 1
                buf.append(int(s[i + 2:j] or "0", 16) & 0xFF)
                i = j
                continue
            buf += _ESC.get(d, d).encode("utf-8")
            i += 2
            continue
        buf += c.encode("utf-8")
        i += 1
    return buf.decode("utf-8", "replace"), i + 1


def parse_pbtxt(s: str) -> dict:
    """Parse protobuf text format into nested dicts (repeated fields become lists)."""
    stack = [{}]
    keys = []
    i, n = 0, len(s)
    pending = None

    def put(k, v):
        d = stack[-1]
        if k in d:
            if not isinstance(d[k], list) or not d.get("_rep_" + k):
                d[k] = [d[k]]
                d["_rep_" + k] = True
            d[k].append(v)
        else:
            d[k] = v

    while i < n:
        c = s[i]
        if c.isspace() or c in ",;:":
            i += 1
        elif c == "#":
            while i < n and s[i] != "\n":
                i += 1
        elif c in "{<":
            child = {}
            put(pending or "_", child)
            stack.append(child)
            keys.append(pending)
            pending = None
            i += 1
        elif c in "}>":
            if len(stack) > 1:
                stack.pop()
                keys.pop()
            i += 1
        elif c in "\"'":
            v, i = _string(s, i)
            while True:  # adjacent literals concatenate
                j = i
                while j < n and s[j].isspace():
                    j += 1
                if j < n and s[j] in "\"'":
                    more, i = _string(s, j)
                    v += more
                else:
                    break
            put(pending or "_", v)
            pending = None
        else:
            j = i
            while j < n and not s[j].isspace() and s[j] not in ":{}<>,;\"'#":
                j += 1
            if j == i:
                j = i + 1
            tok = s[i:j]
            i = j
            if pending is None:
                pending = tok
            else:
                put(pending, tok)
                pending = None
    root = stack[0]

    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if not k.startswith("_rep_")}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    return clean(root)
