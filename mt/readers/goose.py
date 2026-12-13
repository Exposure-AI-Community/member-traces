"""Goose (Block, `goose` CLI and desktop app): sessions in SQLite, older builds in JSONL files.

Where it keeps history (verified against block/goose v1.63.0 source: crates/goose/src/config/paths.rs,
crates/goose/src/session/{session_manager.rs, legacy.rs}, crates/oi-kit-provider-types/src/conversation/
message.rs; and the etcetera 0.11 crate it uses for directories):
- Data dir = etcetera `choose_app_strategy(top_level_domain "Block", author "Block", app "goose")`.data_dir():
  Xdg on Linux AND macOS -> `$XDG_DATA_HOME/goose` or `~/.local/share/goose`;
  Windows -> `%APPDATA%\\Block\\goose\\data` (`~/AppData/Roaming/Block/goose/data`).
  `GOOSE_PATH_ROOT=<abs dir>` overrides it with `<root>/data`. A code comment mentions
  `~/Library/Application Support/Block/goose/` for older macOS installs, so that is checked too.
- `<data>/sessions/sessions.db` (SQLite, sqlx): `sessions(id, name, description, working_dir, recipe_json, ...)`,
  `messages(id, message_id, session_id, role, content_json, created_timestamp, metadata_json, ...)`,
  `threads`, `thread_messages(thread_id, role, content_json, ...)`, `usage_ledger`, `session_tags`, ...
  Every table is dumped generically, one record per row.
- Legacy `<data>/sessions/<name>.jsonl` (pre-SQLite; imported on first start, the files are left in place):
  line 1 = session metadata (description, working_dir, ...), then one `Message` per line.
- Message = `{id, role: user|assistant, created, content: [...], metadata}`; content blocks are tagged by
  `type` (camelCase): text{text}, image{data}, document{data}, toolRequest{toolCall:{status, value:{name,
  arguments}}}, toolResponse{toolResult:{status, value:{content:[...]}}}, toolConfirmationRequest{arguments},
  frontendToolRequest{toolCall}, actionRequired{data}, thinking{thinking, signature},
  redactedThinking{data}, systemNotification{msg}, error.
Not covered: the pre-1.0 Python goose (different tool, not verified).
"""
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from typing import Iterator, List, Tuple

from .base import Reader, Source, leaves

MESSAGE_TABLES = {"messages", "thread_messages"}


def _maybe_json(v):
    if isinstance(v, str):
        s = v.lstrip()
        if s[:1] in ("{", "["):
            try:
                return json.loads(v)
            except ValueError:
                return v
    elif isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return "[removed: %d bytes, sha256 %s]" % (len(b), hashlib.sha256(b).hexdigest()[:16])
    return v


def _walk(v, kind) -> Iterator[Tuple[str, str]]:
    if isinstance(v, str):
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, kind)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from _walk(x, kind)


def _block(b, role) -> Iterator[Tuple[str, str]]:
    if not isinstance(b, dict):
        yield from _walk(b, "other")
        return
    t = b.get("type")
    text_kind = {"user": "human", "assistant": "assistant"}.get(role, "other")
    fields = {
        "text": {"text": text_kind},
        "toolRequest": {"toolCall": "tool_input"},
        "frontendToolRequest": {"toolCall": "tool_input"},
        "toolConfirmationRequest": {"arguments": "tool_input"},
        "toolResponse": {"toolResult": "tool_result"},
        "thinking": {"thinking": "thinking"},
    }.get(t, {})
    for k, v in b.items():
        yield "other", k
        yield from _walk(v, fields.get(k, "other"))


def _content(v, role) -> Iterator[Tuple[str, str]]:
    if isinstance(v, list):
        for b in v:
            yield from _block(b, role)
    else:
        yield from _walk(v, "other")


def _message(m) -> Iterator[Tuple[str, str]]:
    role = m.get("role")
    for k, v in m.items():
        yield "other", k
        if k == "content":
            yield from _content(v, role)
        else:
            yield from _walk(v, "other")


class GooseReader(Reader):
    name = "goose"

    def _is_real_home(self) -> bool:
        return os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~"))

    def data_dirs(self) -> List[str]:
        h = self.home
        dirs = []
        if self._is_real_home():   # env overrides only for the real user, so a fixture never reads this machine
            root = os.environ.get("GOOSE_PATH_ROOT")
            if root and os.path.isabs(root):
                dirs.append(os.path.join(root, "data"))
            xdg = os.environ.get("XDG_DATA_HOME")
            if xdg and os.path.isabs(xdg):
                dirs.append(os.path.join(xdg, "goose"))
            appdata = os.environ.get("APPDATA")
            if appdata and os.path.isabs(appdata):
                dirs.append(os.path.join(appdata, "Block", "goose", "data"))
        dirs += [
            os.path.join(h, ".local", "share", "goose"),
            os.path.join(h, "AppData", "Roaming", "Block", "goose", "data"),
            os.path.join(h, "Library", "Application Support", "Block", "goose"),
        ]
        out, seen = [], set()
        for d in dirs:
            r = os.path.realpath(d)
            if r not in seen and os.path.isdir(os.path.join(d, "sessions")):
                seen.add(r)
                out.append(d)
        return out

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        for d in self.data_dirs():
            s = os.path.join(d, "sessions")
            files = [os.path.join(s, "sessions.db")] + sorted(glob.glob(os.path.join(s, "*.jsonl")))
            for p in files:
                if os.path.isfile(p):
                    rel = os.path.relpath(p, home)
                    if rel.startswith(".."):
                        rel = "goose/" + os.path.relpath(p, os.path.dirname(d))
                    yield Source(self.name, rel.replace(os.sep, "/"), p)

    def records(self, src: Source) -> Iterator[dict]:
        if src.path.endswith(".db"):
            yield from self._db_records(src.path)
            return
        first = True
        for rec in super().records(src):
            if first and isinstance(rec, dict) and "_unparsed" not in rec:
                rec = {"_session": rec}
            first = False
            yield rec if isinstance(rec, dict) else {"_value": rec}

    def _db_records(self, path: str) -> Iterator[dict]:
        with tempfile.TemporaryDirectory(prefix="mt-goose-") as tmp:
            copy = os.path.join(tmp, "sessions.db")
            try:
                shutil.copyfile(path, copy)
                for ext in ("-wal", "-shm"):
                    if os.path.isfile(path + ext):
                        shutil.copyfile(path + ext, copy + ext)
                con = sqlite3.connect("file:%s?mode=ro" % copy, uri=True)
            except (OSError, sqlite3.Error) as e:
                yield {"_error": "cannot open: %s" % type(e).__name__}
                return
            try:
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
                for t in tables:
                    cur = con.execute('SELECT * FROM "%s"' % t.replace('"', '""'))
                    cols = [c[0] for c in cur.description]
                    for row in cur:
                        yield {"table": t, "row": {c: _maybe_json(v) for c, v in zip(cols, row)}}
            except sqlite3.Error as e:
                yield {"_error": "read failed: %s" % type(e).__name__}
            finally:
                con.close()

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if set(rec) == {"table", "row"} and isinstance(rec.get("row"), dict):
            t, row = rec["table"], rec["row"]
            for s in ("table", t, "row"):
                yield "other", s
            for k, v in row.items():
                yield "other", k
                if t in MESSAGE_TABLES and k == "content_json":
                    yield from _content(v, row.get("role"))
                else:
                    yield from _walk(v, "other")
        elif "role" in rec and "content" in rec:
            yield from _message(rec)
        else:
            for s in leaves(rec):
                yield "other", s


READER = GooseReader
