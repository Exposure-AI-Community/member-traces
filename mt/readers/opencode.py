"""opencode (sst/opencode, now anomalyco/opencode): sessions in SQLite, older builds in per-item JSON files.

Where it keeps history (verified against the opencode source, tags v1.0.0, v1.2.0, v2.5.1):
- Data dir: `xdg-basedir`'s data home + "/opencode", i.e. `$XDG_DATA_HOME/opencode` or `~/.local/share/opencode`
  on Linux, macOS and Windows alike (xdg-basedir falls back to `<home>/.local/share` everywhere).
- `opencode.db` (SQLite, WAL), or `opencode-<channel>.db` for non-release channels. Tables move fast
  (60+ migrations), so every table is dumped generically. The ones that carry the conversation:
    v1: `message(id, session_id, data)` with data.role user|assistant,
        `part(id, message_id, session_id, data)` with data.type text|reasoning|tool|file|subtask|...,
        tool data.state = {input, output | error, title, metadata, raw}.
    v2: `session_message(id, session_id, type, data)` with type user|assistant|synthetic|system|skill|shell|
        compaction|idle|...; user.text, assistant.content[] of text|reasoning|tool parts,
        `session_part(message_id, ordinal, type, call_id, data)` = assistant content items,
        tool state = {status, input, content | error, metadata}.
  Credential tables (`credential`, `account`, `control_account`, `env_secret`) are never read.
- `storage/**.json` (pre-SQLite builds; kept after migration): `session/<project>/<id>.json`,
  `message/<session>/<id>.json`, `part/<message>/<id>.json`, `project/`, `todo/`, ..., and the even older
  `storage/session/{info,message,part}/...` layout.
"""
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from typing import Dict, Iterator, Optional, Tuple

from .base import Reader, Source, strip_blobs

SKIP_TABLES = {"credential", "account", "control_account", "env_secret"}   # tokens / API keys, never exported
SECRET_KEYS = {"secret", "access_token", "refresh_token", "api_key", "apiKey"}
TOOL_INPUT_KEYS = {"input", "raw"}
TOOL_RESULT_KEYS = {"output", "error", "content", "title", "metadata", "attachments"}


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
    """Every string under v as `kind`; dict keys are structure, so "other"."""
    if isinstance(v, str):
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, kind)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from _walk(x, kind)


def _tool_state(state) -> Iterator[Tuple[str, str]]:
    if not isinstance(state, dict):
        yield from _walk(state, "tool_input")   # v2 streaming state may be a bare string
        return
    for k, x in state.items():
        yield "other", k
        if k in TOOL_INPUT_KEYS:
            yield from _walk(x, "tool_input")
        elif k in TOOL_RESULT_KEYS:
            yield from _walk(x, "tool_result")
        else:
            yield from _walk(x, "other")


def _part(p, role: Optional[str], ptype: Optional[str] = None) -> Iterator[Tuple[str, str]]:
    """One message part (v1 `part` data, v2 assistant content item / `session_part` data)."""
    if not isinstance(p, dict):
        yield from _walk(p, "other")
        return
    t = p.get("type") or ptype
    if t == "text":
        if p.get("synthetic") or p.get("ignored"):
            main = "other"
        else:
            main = "human" if role == "user" else "assistant" if role == "assistant" else "other"
    elif t == "reasoning":
        main = "thinking"
    else:
        main = None
    for k, x in p.items():
        yield "other", k
        if t == "tool" and k == "state":
            yield from _tool_state(x)
        elif main and k == "text":
            yield from _walk(x, main)
        else:
            yield from _walk(x, "other")


def _v2_message(d, mtype: Optional[str]) -> Iterator[Tuple[str, str]]:
    """v2 `session_message` data."""
    if not isinstance(d, dict):
        yield from _walk(d, "other")
        return
    t = d.get("type") or mtype
    for k, x in d.items():
        yield "other", k
        if t == "user" and k == "text":
            yield from _walk(x, "human")
        elif t == "assistant" and k == "content" and isinstance(x, list):
            for item in x:
                yield from _part(item, "assistant")
        elif t == "shell" and k == "command":
            yield from _walk(x, "human")
        elif t == "shell" and k == "output":
            yield from _walk(x, "tool_result")
        elif t == "compaction" and k == "summary":
            yield from _walk(x, "assistant")
        else:
            yield from _walk(x, "other")


def _prompt(v) -> Iterator[Tuple[str, str]]:
    """A queued user prompt (`session_input.prompt`, user `session_inbox.payload`): its text is typed."""
    if isinstance(v, str):
        yield "human", v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from (_walk(x, "human") if k == "text" else _prompt(x) if k == "prompt" else _walk(x, "other"))
    else:
        yield from _walk(v, "other")


class OpencodeReader(Reader):
    name = "opencode"

    def __init__(self, home: str):
        super().__init__(home)
        self._json_roles = None   # message id -> role, for storage/ part files

    # -- where ---------------------------------------------------------------------------------
    def data_dir(self) -> str:
        xdg = os.environ.get("XDG_DATA_HOME")
        # Honour XDG only for the real user's home, so a fixture home never reads the machine's store.
        if xdg and os.path.isabs(xdg) and os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~")):
            return os.path.join(xdg, "opencode")
        return os.path.join(self.home, ".local", "share", "opencode")

    def sources(self) -> Iterator[Source]:
        d = self.data_dir()
        if not os.path.isdir(d):
            return
        for p in sorted(glob.glob(os.path.join(d, "opencode*.db"))):
            if os.path.isfile(p):
                yield Source(self.name, os.path.basename(p), p)
        storage = os.path.join(d, "storage")
        if os.path.isdir(storage):
            for root, dirs, files in os.walk(storage):
                dirs.sort()
                for f in sorted(files):
                    if f.endswith(".json"):
                        p = os.path.join(root, f)
                        yield Source(self.name, "storage/" + os.path.relpath(p, storage).replace(os.sep, "/"), p)

    # -- what ----------------------------------------------------------------------------------
    def records(self, src: Source) -> Iterator[dict]:
        if src.path.endswith(".db"):
            yield from self._db_records(src.path)
            return
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                obj = json.load(fh)
        except ValueError:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                obj = {"_unparsed": fh.read()}
        yield obj if isinstance(obj, dict) else {"_value": obj}

    def _db_records(self, path: str) -> Iterator[dict]:
        with tempfile.TemporaryDirectory(prefix="mt-opencode-") as tmp:
            copy = os.path.join(tmp, "opencode.db")
            shutil.copyfile(path, copy)
            for ext in ("-wal", "-shm"):
                if os.path.isfile(path + ext):
                    shutil.copyfile(path + ext, copy + ext)
            con = sqlite3.connect("file:%s?mode=ro" % copy, uri=True)
            try:
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
                roles = {}   # type: Dict[str, str]
                if "message" in tables:
                    for mid, data in con.execute("SELECT id, data FROM message"):
                        d = _maybe_json(data)
                        if isinstance(d, dict) and isinstance(d.get("role"), str):
                            roles[mid] = d["role"]
                for t in tables:
                    if t in SKIP_TABLES:
                        continue
                    cur = con.execute('SELECT * FROM "%s"' % t.replace('"', '""'))
                    cols = [c[0] for c in cur.description]
                    for row in cur:
                        rec = {"table": t, "row": {c: _maybe_json(v) for c, v in zip(cols, row)}}
                        if t == "part":
                            rec["role"] = roles.get(rec["row"].get("message_id"))
                        yield rec
            finally:
                con.close()

    def structural(self, rec: dict) -> dict:
        return _drop_secrets(strip_blobs(rec))

    # -- kinds ---------------------------------------------------------------------------------
    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if set(rec) <= {"table", "row", "role"} and isinstance(rec.get("row"), dict) and isinstance(rec.get("table"), str):
            yield from self._row_texts(rec)
        else:
            yield from self._json_texts(rec)

    def _row_texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t, row = rec["table"], rec["row"]
        yield "other", "table"
        yield "other", t
        yield "other", "row"
        if "role" in rec:
            yield "other", "role"
            yield from _walk(rec["role"], "other")
        for k, x in row.items():
            yield "other", k
            if k == "data" and t == "part":
                yield from _part(x, rec.get("role"))
            elif k == "data" and t == "message" and isinstance(x, dict):
                yield from _walk(x, "other")   # v1 message: metadata only, text lives in parts
            elif k == "data" and t == "session_message":
                yield from _v2_message(x, row.get("type"))
            elif k == "data" and t == "session_part":
                yield from _part(x, "assistant", row.get("type"))
            elif t == "session_input" and k == "prompt":
                yield from _prompt(x)
            elif t == "session_inbox" and k == "payload" and row.get("type") == "user":
                yield from _prompt(x)
            elif t == "todo" and k == "content":
                yield from _walk(x, "assistant")
            else:
                yield from _walk(x, "other")

    def _json_texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if isinstance(rec.get("messageID"), str) and isinstance(rec.get("type"), str):     # storage part
            yield from _part(rec, self._role_of(rec["messageID"]))
        else:   # session, message (metadata only: its text lives in parts), project, todo, ...
            yield from _walk(rec, "other")

    def _role_of(self, message_id: str) -> Optional[str]:
        if self._json_roles is None:
            self._json_roles = {}
            storage = os.path.join(self.data_dir(), "storage")
            pats = [os.path.join(storage, "message", "*", "*.json"),
                    os.path.join(storage, "session", "message", "*", "*.json")]
            for pat in pats:
                for p in glob.glob(pat):
                    try:
                        with open(p, encoding="utf-8", errors="replace") as fh:
                            d = json.load(fh)
                    except (OSError, ValueError):
                        continue
                    if isinstance(d, dict) and isinstance(d.get("role"), str):
                        self._json_roles[d.get("id") or os.path.basename(p)[:-5]] = d["role"]
        return self._json_roles.get(message_id)


def _drop_secrets(v):
    if isinstance(v, list):
        return [_drop_secrets(x) for x in v]
    if isinstance(v, dict):
        return {k: ("" if k in SECRET_KEYS and isinstance(x, str) else _drop_secrets(x)) for k, x in v.items()}
    return v


READER = OpencodeReader
