"""OpenHands (All-Hands-AI/OpenHands, now github.com/OpenHands/OpenHands): CLI, local GUI server and SDK.

Where it keeps history. All roots are `~/.openhands` on Linux, macOS and Windows alike (`Path.home()` /
`expanduser("~/.openhands")`); verified against:
- openhands-ai 0.37.0 wheel and OpenHands tags 0.59.0 / 1.0.0 (`openhands/storage/locations.py`,
  `openhands/core/config/openhands_config.py`): V0 file store at `file_store_path`, default `~/.openhands`
  since ~0.4x (0.37 defaulted to `/tmp/openhands_file_store`, which is not read here). Env override
  `FILE_STORE_PATH` (or config.toml `file_store_path`).
    `sessions/<sid>/events/<n>.json`  one event per file (event_to_dict: action|observation, source, args,
                                      content, extras, tool_call_metadata, ...)
    `sessions/<sid>/metadata.json`    title, repository, model, ...
    `users/<uid>/conversations/<sid>/...` same, for multi-user stores
    `sessions/<sid>/init.json` (ConversationInitData: provider tokens, custom secrets) and `*.pkl`
    (agent_state, conversation_stats; pickles) are never read.
- OpenHands 1.0.0 V1 app server (`openhands/app_server/config.py`, `event/filesystem_event_service.py`,
  `services/db_session_injector.py`): persistence dir `$OH_PERSISTENCE_DIR` or `~/.openhands`;
    `v1/events/<conversation uuid>/<YYYYmmddHHMMSS>_<Kind>_<hex>` (no extension; SDK event JSON)
    `openhands.db` (SQLite: conversation_metadata, app_conversation_start_task.request carries the
    initial user message, event_callback, ...); every table dumped, secret-named fields blanked.
- openhands CLI 1.2.1 (`openhands_cli/locations.py`: `~/.openhands/conversations`, hardcoded) and
  openhands-sdk 1.69.0 (`conversation/persistence_const.py`, `state.py`, `event/**`):
    `conversations/<id>/base_state.json`   agent + LLM config (api_key masked/encrypted; blanked anyway)
    `conversations/<id>/events/event-<idx:05d>-<event id>.json`  SDK events with "kind": MessageEvent
    {source, llm_message{role, content[], reasoning_content, thinking_blocks, tool_calls}}, ActionEvent
    {thought[], reasoning_content, action, tool_call{arguments}}, ObservationEvent{observation},
    AgentErrorEvent{error}, Condensation{summary}, SystemPromptEvent, ...
Never read: `settings.json`, `secrets.json`, `agent_settings.json`, `mcp.json`, `init.json`, pickles.
Not on disk here: OpenHands Cloud conversations (server side) and agent-server stores inside Docker sandboxes.
Env overrides (FILE_STORE_PATH, OH_PERSISTENCE_DIR) are honoured only when `home` is the real home.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from typing import Iterator, List, Tuple

from .base import Reader, Source, strip_blobs

SKIP_FILES = {"settings.json", "secrets.json", "agent_settings.json", "mcp.json", "init.json"}
SECRET_KEYS = {"api_key", "llm_api_key", "aws_access_key_id", "aws_secret_access_key", "secret", "secrets",
               "custom_secrets", "git_provider_tokens", "provider_tokens", "access_token", "refresh_token",
               "session_api_key", "token", "password", "secret_registry", "secret_sources"}
SUBDIRS = ("sessions", "users", "conversations", "v1")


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


def _fields(d, kinds, default="other") -> Iterator[Tuple[str, str]]:
    """Walk dict d, tagging each top-level field by kinds[key] (default otherwise)."""
    if not isinstance(d, dict):
        yield from _walk(d, default)
        return
    for k, x in d.items():
        yield "other", k
        kind = kinds.get(k, default)
        yield from (kind(x) if callable(kind) else _walk(x, kind))


def _thinking_blocks(v):
    out = []
    for b in v if isinstance(v, list) else [v]:
        out.extend(_fields(b, {"thinking": "thinking"}) if isinstance(b, dict) else _walk(b, "thinking"))
    return iter(out)


def _llm_message(m, text_kind) -> Iterator[Tuple[str, str]]:
    def content(v):
        if isinstance(v, list):
            for c in v:
                yield from _fields(c, {"text": text_kind})
        else:
            yield from _walk(v, text_kind)
    yield from _fields(m, {"content": content, "reasoning_content": "thinking",
                           "thinking_blocks": _thinking_blocks, "tool_calls": "tool_input"})


def _sdk_event(rec) -> Iterator[Tuple[str, str]]:
    kind = rec.get("kind")
    if kind == "MessageEvent":
        lm = rec.get("llm_message")
        role = lm.get("role") if isinstance(lm, dict) else None
        tk = "human" if rec.get("source") == "user" or role == "user" else \
            "assistant" if role == "assistant" or rec.get("source") == "agent" else "other"
        yield from _fields(rec, {"llm_message": lambda v: _llm_message(v, tk)})
    elif kind == "ActionEvent":
        yield from _fields(rec, {"thought": "thinking", "reasoning_content": "thinking",
                                 "thinking_blocks": _thinking_blocks, "action": "tool_input",
                                 "tool_call": "tool_input", "summary": "assistant"})
    elif kind == "ObservationEvent":
        yield from _fields(rec, {"observation": "tool_result"})
    elif kind == "AgentErrorEvent":
        yield from _fields(rec, {"error": "tool_result"})
    elif kind == "UserRejectObservation":
        yield from _fields(rec, {"rejection_reason": "human" if rec.get("rejection_source") == "user" else "other"})
    elif kind in ("Condensation", "CondensationSummaryEvent"):
        yield from _fields(rec, {"summary": "assistant"})
    else:
        yield from _walk(rec, "other")


def _v0_event(rec) -> Iterator[Tuple[str, str]]:
    if "action" in rec:
        is_msg = rec.get("action") in ("message", "system")
        if rec.get("action") == "system":
            ck = "other"
        else:
            ck = "human" if rec.get("source") == "user" else "assistant"
        args = {"content": ck, "thought": "thinking", "reasoning_content": "thinking"}
        rest = "other" if is_msg else "tool_input"
        yield from _fields(rec, {"args": lambda v: _fields(v, args, rest),
                                 "message": ck if is_msg else "other",
                                 "tool_call_metadata": "tool_input"})
    else:
        yield from _fields(rec, {"content": "tool_result", "extras": "tool_result", "message": "tool_result",
                                 "tool_call_metadata": "tool_input"})


def _start_request(v) -> Iterator[Tuple[str, str]]:
    """app_conversation_start_task.request: initial_message text is what the person typed."""
    def msg(m):
        return _fields(m, {"content": lambda c: (_walk(c, "human") if isinstance(c, str) else
                                                 (t for item in c for t in _fields(item, {"text": "human"})))})
    yield from _fields(v, {"initial_message": msg})


def _maybe_json(v):
    if isinstance(v, str) and v.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(v)
        except ValueError:
            return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return "[removed: %d bytes, sha256 %s]" % (len(b), hashlib.sha256(b).hexdigest()[:16])
    return v


def _drop_secrets(v):
    if isinstance(v, list):
        return [_drop_secrets(x) for x in v]
    if isinstance(v, dict):
        return {k: ("" if k in SECRET_KEYS and x not in (None, "") else _drop_secrets(x)) for k, x in v.items()}
    return v


class OpenhandsReader(Reader):
    name = "openhands"

    def roots(self) -> List[Tuple[str, str]]:
        """(prefix for rel, directory)."""
        home = os.path.join(self.home, ".openhands")
        out = [(".openhands", home)]
        if os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~")):
            for env in ("FILE_STORE_PATH", "OH_PERSISTENCE_DIR"):
                p = os.environ.get(env)
                if p:
                    p = os.path.expanduser(p)
                    if os.path.isabs(p) and all(os.path.realpath(p) != os.path.realpath(d) for _, d in out):
                        out.append((env, p))
        return out

    def sources(self) -> Iterator[Source]:
        for prefix, root in self.roots():
            if not os.path.isdir(root):
                continue
            db = os.path.join(root, "openhands.db")
            if os.path.isfile(db):
                yield Source(self.name, prefix + "/openhands.db", db)
            for sub in SUBDIRS:
                top = os.path.join(root, sub)
                if not os.path.isdir(top):
                    continue
                for dirpath, dirnames, filenames in os.walk(top, onerror=lambda e: None):
                    dirnames.sort()
                    rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
                    v1_events = rel_dir.startswith("v1/events/")
                    for f in sorted(filenames):
                        if f in SKIP_FILES:
                            continue
                        if not (f.endswith(".json") or (v1_events and "." not in f)):
                            continue
                        p = os.path.join(dirpath, f)
                        if os.path.isfile(p):
                            yield Source(self.name, "%s/%s/%s" % (prefix, rel_dir, f), p)

    def records(self, src: Source) -> Iterator[dict]:
        if src.path.endswith(".db"):
            yield from self._db_records(src.path)
            return
        with open(src.path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = {"_unparsed": raw}
        yield obj if isinstance(obj, dict) else {"_value": obj}

    def _db_records(self, path: str) -> Iterator[dict]:
        with tempfile.TemporaryDirectory(prefix="mt-openhands-") as tmp:
            copy = os.path.join(tmp, "openhands.db")
            shutil.copyfile(path, copy)
            for ext in ("-wal", "-shm"):
                if os.path.isfile(path + ext):
                    shutil.copyfile(path + ext, copy + ext)
            con = sqlite3.connect("file:%s?mode=ro" % copy, uri=True)
            try:
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
                for t in tables:
                    if "secret" in t.lower() or "token" in t.lower():
                        continue
                    cur = con.execute('SELECT * FROM "%s"' % t.replace('"', '""'))
                    cols = [c[0] for c in cur.description]
                    for row in cur:
                        yield {"table": t, "row": {c: _maybe_json(v) for c, v in zip(cols, row)}}
            finally:
                con.close()

    def structural(self, rec: dict) -> dict:
        return _drop_secrets(strip_blobs(rec))

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if set(rec) == {"table", "row"} and isinstance(rec.get("row"), dict):
            t = rec["table"]
            yield "other", "table"
            yield from _walk(t, "other")
            yield "other", "row"
            if t == "app_conversation_start_task":
                yield from _fields(rec["row"], {"request": _start_request})
            else:
                yield from _walk(rec["row"], "other")
        elif isinstance(rec.get("kind"), str):
            yield from _sdk_event(rec)
        elif "action" in rec or "observation" in rec:
            yield from _v0_event(rec)
        else:
            yield from _walk(rec, "other")


READER = OpenhandsReader
