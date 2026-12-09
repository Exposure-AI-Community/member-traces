"""Cursor: the editor's chat database, its agent transcripts, and the cursor-agent CLI's chat stores.

Where Cursor keeps chats (checked against open-source readers, Cursor itself publishes no schema):

- Editor, all workspaces: `<Cursor>/User/globalStorage/state.vscdb`, SQLite. Table `cursorDiskKV` (key, value)
  holds one JSON document per key: `composerData:<composerId>` is a chat (name, draft `text`/`richText`,
  `fullConversationHeadersOnly` or an older inline `conversation`), `bubbleId:<composerId>:<bubbleId>` is
  one turn (`type` 1 = user, 2 = assistant; `text`, `richText`, `thinking.text`, and `toolFormerData`
  with `name`, `params`/`rawArgs` and `result` inline). `composerConvHeaders:*`, `checkpointId:*`,
  `codeBlockDiff:*` and other keys sit beside them; the whole table is Cursor's AI store, so all of it
  is exported. `<Cursor>` is `~/Library/Application Support/Cursor`, `~/.config/Cursor` or
  `%APPDATA%/Cursor`.
- Editor, per workspace: `<Cursor>/User/workspaceStorage/<hash>/state.vscdb`, table `ItemTable`, keys
  such as `aiService.prompts`, `aiService.generations`, `composer.composerData` and the old chat panel's
  `workbench.panel.aichat.view.aichat.chatdata` (tabs of bubbles, `type` "user" / "ai").
  `ItemTable` also holds ordinary editor state and login tokens, so only chat-looking keys are exported.
- Agent transcripts: `~/.cursor/projects/<project>/agent-transcripts/`, flat `<id>.jsonl|.txt`, nested
  `<id>/<id>.jsonl`, and `<id>/subagents/<sub>.jsonl`. JSONL lines are `{"role", "message": {"content":
  [parts]}}`; `.txt` files are blocks under `user:` / `assistant:` lines.
- cursor-agent CLI: `~/.cursor/chats/<md5(cwd)>/<chatId>/store.db`, SQLite with `meta(key, value)`
  (row "0" is hex-encoded JSON: agentId, name, latestRootBlobId, ...) and `blobs(id, data)`,
  content-addressed by SHA-256. Message blobs are AI SDK messages as JSON (role system/user/assistant/
  tool; parts text, reasoning, tool-call, tool-result); the tree blobs are protobuf. A `meta.json`
  (title, cwd) may sit beside it.

Every SQLite file is copied with its -wal/-shm into a temporary directory and read from the copy:
the store itself is never opened, so it is never written.
"""
import json
import os
import re
import shutil
import sqlite3
import tempfile
from typing import Iterator, List, Optional, Tuple

from .base import Reader, Source, blob_note

# Cursor's per-user data folder, by platform, relative to home.
APP_DIRS = (
    ("Library", "Application Support", "Cursor"),     # macOS
    (".config", "Cursor"),                            # Linux
    ("AppData", "Roaming", "Cursor"),                 # Windows
)

# ItemTable keys worth exporting: chat-shaped. Login state lives in the same table and is never exported.
_CHAT_KEY = re.compile(r"aiservice|aichat|composer|chat|prompt|generation|bubble", re.I)
_SECRET_KEY = re.compile(r"auth|token|secret|password|credential|apikey|api_key|session", re.I)

# Turn markers.
_ROLE = {1: "human", 2: "assistant", "user": "human", "human": "human", "ai": "assistant",
         "assistant": "assistant", "tool": "tool_result", "system": "other"}
_PART = {"text": None, "tool_use": "tool_input", "tool-call": "tool_input", "tool_call": "tool_input",
         "tool_result": "tool_result", "tool-result": "tool_result", "reasoning": "thinking",
         "thinking": "thinking", "redacted_thinking": "thinking"}
# Keys whose value carries the message's own kind; any other key in a message is metadata ("other").
_TEXT_KEYS = {"text", "richText", "rawText", "content", "message", "parts", "textDescription", "initText"}
_THINK_KEYS = {"thinking", "reasoning", "allThinkingBlocks", "thinkingBlocks"}
_TOOL_KEYS = {"toolFormerData", "toolCalls", "tool_calls"}
_RESULT_KEYS = {"result", "results", "output", "toolResult", "toolResults"}
_TOOL_KINDS = ("tool_input", "tool_result")


def _is_bubble(d: dict) -> bool:
    return "bubbleId" in d or "text" in d or "richText" in d or "toolFormerData" in d


def _own_kind(d: dict, kind: str) -> str:
    role = d.get("role")
    if isinstance(role, str) and role in _ROLE:
        return _ROLE[role]
    t = d.get("type")
    if isinstance(t, bool):
        return kind
    if isinstance(t, int) and t in (1, 2) and _is_bubble(d):
        return _ROLE[t]
    if isinstance(t, str):
        if t in ("user", "ai") and _is_bubble(d):
            return _ROLE[t]
        if t in _PART:
            return _PART[t] or kind
    return kind


def _walk(v, kind: str) -> Iterator[Tuple[str, str]]:
    """Every string in `v` exactly once (dict keys as "other"), each with the kind of text it is."""
    if isinstance(v, str):
        if kind == "other" and "<user_query>" in v:
            kind = "human"
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, kind)
    elif isinstance(v, dict):
        own = _own_kind(v, kind)
        for k, x in v.items():
            yield "other", k
            if k in _TEXT_KEYS:
                ck = own
            elif k in _THINK_KEYS:
                ck = "thinking"
            elif k in _TOOL_KEYS:
                ck = "tool_input"
            elif k in _RESULT_KEYS and own in _TOOL_KINDS:
                ck = "tool_result"
            elif own in _TOOL_KINDS:
                ck = own
            else:
                ck = "other"
            yield from _walk(x, ck)


# ---- generic protobuf, for the CLI store's tree blobs ----

def _varint(b: bytes, i: int) -> Tuple[int, int]:
    n = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("varint")
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return n, i


def _printable(s: str) -> bool:
    return all(c in "\n\r\t" or (c >= " " and c != "\x7f") for c in s)


def _pb_bytes(b: bytes, depth: int):
    try:
        s = b.decode("utf-8")
        if _printable(s):
            return s
    except UnicodeDecodeError:
        pass
    if depth < 32 and b:
        nested = _pb(b, depth + 1)
        if nested is not None:
            return nested
    if len(b) == 32:
        return "id:" + b.hex()       # a blob id
    if len(b) <= 64:
        return "hex:" + b.hex()
    return blob_note(b.hex())


def _pb(b: bytes, depth: int = 0) -> Optional[List[list]]:
    """Wire-format decode without a schema: [[field, value], ...], or None if `b` is not a message."""
    out = []
    i = 0
    try:
        while i < len(b):
            tag, i = _varint(b, i)
            field, wire = tag >> 3, tag & 7
            if field == 0:
                return None
            if wire == 0:
                val, i = _varint(b, i)
            elif wire == 1:
                if i + 8 > len(b):
                    return None
                val, i = "hex:" + b[i:i + 8].hex(), i + 8
            elif wire == 5:
                if i + 4 > len(b):
                    return None
                val, i = "hex:" + b[i:i + 4].hex(), i + 4
            elif wire == 2:
                n, i = _varint(b, i)
                if i + n > len(b):
                    return None
                val, i = _pb_bytes(b[i:i + n], depth), i + n
            else:
                return None
            out.append([field, val])
    except ValueError:
        return None
    return out


def _decode_blob(data) -> Tuple[str, object]:
    """(encoding, value) for one `blobs.data`: JSON, protobuf, text, or an opaque note."""
    if data is None:
        return "null", None
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogatepass")
    head = data.lstrip()[:1]
    if head in (b"{", b"["):
        try:
            return "json", json.loads(data.decode("utf-8"))
        except ValueError:
            pass
    fields = _pb(data) if data else None
    if fields:
        return "protobuf", fields
    try:
        return "text", data.decode("utf-8")
    except UnicodeDecodeError:
        return "binary", blob_note(data.hex())


def _text_value(raw):
    """A kv value as JSON when it parses, else text, else an opaque note."""
    if raw is None:
        return None
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return blob_note(raw.hex())
    if isinstance(raw, str):
        s = raw.strip()
        if s[:1] in ("{", "[", '"') or s in ("true", "false", "null") or re.match(r"-?\d", s or "x"):
            try:
                return json.loads(s)
            except ValueError:
                pass
    return raw


class _Snapshot:
    """A private copy of a SQLite file and its -wal/-shm, opened read-only."""

    def __init__(self, path: str):
        self.path = path
        self.tmp = None
        self.conn = None

    def __enter__(self) -> sqlite3.Connection:
        self.tmp = tempfile.TemporaryDirectory(prefix="mt-cursor-")
        dst = os.path.join(self.tmp.name, "db.sqlite")
        shutil.copyfile(self.path, dst)
        for side in ("-wal", "-shm"):
            if os.path.isfile(self.path + side):
                shutil.copyfile(self.path + side, dst + side)
        try:
            self.conn = sqlite3.connect("file:%s?mode=ro" % dst, uri=True)
            self.conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error:
            # A -wal without its -shm cannot be opened read-only. This is our own copy, so let SQLite
            # recover it in place; the original store is still never touched.
            if self.conn is not None:
                self.conn.close()
            self.conn = sqlite3.connect(dst)
        return self.conn

    def __exit__(self, *exc):
        if self.conn is not None:
            self.conn.close()
        self.tmp.cleanup()
        return False


def _tables(conn) -> set:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _listdir(path: str) -> List[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


class CursorReader(Reader):
    name = "cursor"

    # ---- where ----

    def sources(self) -> Iterator[Source]:
        seen = set()

        def src(rel: str, path: str) -> Optional[Source]:
            if rel in seen or not os.path.isfile(path):
                return None
            seen.add(rel)
            return Source(self.name, rel, path)

        out = []
        for parts in APP_DIRS:
            user = os.path.join(self.home, *parts, "User")
            out.append(src("globalStorage/state.vscdb", os.path.join(user, "globalStorage", "state.vscdb")))
            ws_root = os.path.join(user, "workspaceStorage")
            for ws in _listdir(ws_root):
                for f in ("workspace.json", "state.vscdb"):
                    out.append(src("workspaceStorage/%s/%s" % (ws, f), os.path.join(ws_root, ws, f)))

        dot = os.path.join(self.home, ".cursor")
        projects = os.path.join(dot, "projects")
        for proj in _listdir(projects):
            root = os.path.join(projects, proj, "agent-transcripts")
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames.sort()
                for f in sorted(filenames):
                    if f.endswith((".jsonl", ".txt")):
                        p = os.path.join(dirpath, f)
                        sub = os.path.relpath(p, root).replace(os.sep, "/")
                        out.append(src("projects/%s/agent-transcripts/%s" % (proj, sub), p))

        chats = os.path.join(dot, "chats")
        for h in _listdir(chats):
            for chat in _listdir(os.path.join(chats, h)):
                d = os.path.join(chats, h, chat)
                for f in ("meta.json", "store.db"):
                    out.append(src("chats/%s/%s/%s" % (h, chat, f), os.path.join(d, f)))
            # a store directly under chats/<x>/ (older or flatter layouts)
            out.append(src("chats/%s/store.db" % h, os.path.join(chats, h, "store.db")))

        return iter([s for s in out if s is not None])

    # ---- what ----

    def records(self, src: Source) -> Iterator[dict]:
        rel = src.rel
        if rel.endswith(".vscdb"):
            return self._vscdb(src.path)
        if rel.endswith("store.db"):
            return self._store(src.path)
        if rel.endswith(".json"):
            return self._json_file(src.path)
        if rel.endswith(".txt"):
            return self._txt(src.path)
        return super().records(src)

    def _vscdb(self, path: str) -> Iterator[dict]:
        with _Snapshot(path) as conn:
            tables = _tables(conn)
            if "cursorDiskKV" in tables:
                for key, value in conn.execute("SELECT key, value FROM cursorDiskKV ORDER BY rowid"):
                    yield {"table": "cursorDiskKV", "key": key, "value": _text_value(value)}
            if "ItemTable" in tables:
                for key, value in conn.execute("SELECT key, value FROM ItemTable ORDER BY rowid"):
                    k = str(key)
                    if _CHAT_KEY.search(k) and not _SECRET_KEY.search(k):
                        yield {"table": "ItemTable", "key": key, "value": _text_value(value)}

    def _store(self, path: str) -> Iterator[dict]:
        with _Snapshot(path) as conn:
            tables = _tables(conn)
            if "meta" in tables:
                for key, value in conn.execute("SELECT key, value FROM meta ORDER BY rowid"):
                    v = value
                    if isinstance(v, bytes):
                        v = v.decode("utf-8", "replace")
                    if isinstance(v, str) and re.fullmatch(r"(?:[0-9a-fA-F]{2})+", v.strip()):
                        try:
                            decoded = bytes.fromhex(v.strip()).decode("utf-8")
                            if decoded.lstrip()[:1] in ("{", "["):   # hex-written JSON, as Cursor writes row "0"
                                v = decoded
                        except UnicodeDecodeError:
                            pass
                    yield {"table": "meta", "key": key, "value": _text_value(v)}
            if "blobs" in tables:
                for bid, data in conn.execute("SELECT id, data FROM blobs ORDER BY rowid"):
                    enc, val = _decode_blob(data)
                    yield {"table": "blobs", "id": bid, "encoding": enc, "value": val}
            for t in sorted(tables - {"meta", "blobs"}):
                if t.startswith("sqlite_"):
                    continue
                yield {"table": t, "unread": "unknown table, not exported"}

    def _json_file(self, path: str) -> Iterator[dict]:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        try:
            v = json.loads(raw)
        except ValueError:
            yield {"_unparsed": raw}
            return
        yield v if isinstance(v, dict) else {"value": v}

    def _txt(self, path: str) -> Iterator[dict]:
        role = None
        buf = []

        def flush():
            text = "\n".join(buf)
            if role is not None or text.strip():
                return {"role": role, "text": text}
            return None

        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if line.rstrip() in ("user:", "assistant:"):
                    rec = flush()
                    if rec:
                        yield rec
                    role, buf = line.rstrip()[:-1], []
                else:
                    buf.append(line)
        rec = flush()
        if rec:
            yield rec

    # ---- kinds ----

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        table = rec.get("table")
        key = rec.get("key")
        if table in ("cursorDiskKV", "ItemTable") and isinstance(key, str):
            if key.startswith("composerData:") or key.startswith("aiService."):
                inner = "human"      # a chat's draft input, the prompt history
            else:
                inner = "other"      # bubbles and chat panels mark their own turns
            for k, x in rec.items():
                yield "other", k
                yield from _walk(x, inner if k == "value" else "other")
            return
        yield from _walk(rec, "other")


READER = CursorReader
