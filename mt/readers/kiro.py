"""Kiro (AWS): kiro-cli (formerly Amazon Q Developer CLI, `q chat`) and the Kiro IDE.

Where the history lives, and what it was checked against:

- CLI chat database: `data.sqlite3` in `dirs::data_local_dir()/<product>`, product `kiro-cli` or the
  older `amazon-q`: `~/.local/share/<product>` (Linux), `~/Library/Application Support/<product>`
  (macOS), `%LOCALAPPDATA%/<product>` (Windows). Checked against aws/amazon-q-developer-cli
  (commit 15cc8f3, `crates/chat-cli/src/util/paths.rs` `database_path_static`, migrations in
  `database/sqlite_migrations/`), the kiro-cli 3.10.2 Linux binary (its embedded migrations) and
  kirodotdev/KiroCrew `identity_stores.py` (the same three roots for both products).
  Chats are in `conversations(key = cwd, value)` (migration 007) and, from migration 008 on,
  `conversations_v2(key = cwd, conversation_id, value, created_at, updated_at)`. `value` is the JSON
  of `ConversationState` (`cli/chat/conversation.rs`, `message.rs`): `history: [{user, assistant,
  request_metadata}]`, `next_message`, `transcript` (strings; user lines start with "> "),
  `latest_summary: [text, metadata]`, `checkpoint_manager.checkpoints[].history_snapshot`,
  `tangent_state.main_history`. A user message is `{additional_context, env_context, content,
  timestamp, images}` with content `{"Prompt": {prompt}}`, `{"CancelledToolUses": {prompt,
  tool_use_results}}` or `{"ToolUseResults": {tool_use_results: [{tool_use_id, content: [{"Text":
  s} | {"Json": v}], status}]}}`; an assistant message is `{"Response": {message_id, content}}` or
  `{"ToolUse": {message_id, content, tool_uses: [{id, name, orig_name, args, orig_args}]}}`.
  The same file holds `auth_kv` (SSO / Builder ID tokens), `state` (profile, telemetry ids) and
  shell `history`: only the two chat tables are ever read.
- Session folders, `~/.kiro/sessions/` (kiro-cli 3.x and Kiro IDE 1.x; the binary and the IDE's
  extension.js both name `.kiro/sessions`):
  - `<bucket>/sess_<id>/session.json` (title, workspacePaths, ...) and `messages.jsonl`, one
    `{id, timestamp, payload}` per line; `payload.type` is `user` {content, source, contextItems,
    environmentContext}, `assistant` {content, operationType "Say"/"Print"/"Summary"/"Reasoning"},
    `tool_call` {toolName, args, originalArgs}, `tool_result` {content, dispatchedArgs},
    `sub_agent_start` {prompt}, `sub_agent_complete` {response}, and bookkeeping types. Long tool
    output sits in `tool-outputs/*.txt`; subagents in `sub-executions/<id>.jsonl`; `snapshots/`
    holds copies of project files and is skipped. Checked against Kiro IDE 1.7.25
    `extensions/kiro.kiro-agent/dist/extension.js` and kenn-io/agentsview `internal/parser/kiro.go`.
  - kiro-cli 2.x wrote `cli/<uuid>.jsonl` (lines `{kind: "Prompt"|"AssistantMessage"|"ToolResults",
    data: {content: [{kind: "text"|"toolUse"|"toolResult", data}]}}`) beside `<uuid>.json`
    metadata; the shape is agentsview's, not checked in a binary. kiro-cli 3.x also writes
    `session_metadata.json` + `conversation_log.jsonl` (named in the binary; line shape unknown, kept
    as "other" unless it matches a shape above).
- Kiro IDE before 1.x: `<Kiro>/User/globalStorage/kiro.kiroagent/`, `<Kiro>` = `~/.config/Kiro`,
  `~/Library/Application Support/Kiro` or `%APPDATA%/Kiro`. `workspace-sessions/<b64 cwd>/
  sessions.json` (index) and `<sessionId>.json` `{history: [{message: {role, content}, executionId,
  contextItems, promptLogs}]}`; execution records `<hash>/414d1636299d2b9e4ce7e17fb11f63e9/<hash>`
  `{executionId, actions: [{actionType, input, output, message, errorMessage}]}` (say/print ->
  output.message, reasoning -> thinking, userMessage -> message, any other action is a tool).
  Checked against Kiro 0.11.131 and 1.7.25 extension.js (1.x reads them to migrate). `*.chat` files
  (`{chat: [{role: "human"|"bot"|"tool", content}]}`) are read as agentsview `kiro_ide.go` describes
  them; no writer was found in either build. The checkpoint folder
  (74a08cf8613c7dec4db7b264470db812), `profile.json`, `config.json`, `index/` and `dev_data/` are not
  exported. Sign-in tokens (`~/.aws/sso/cache`, `~/.kiro/keys`) are never touched.

Not covered: a chat exported with `/save <path>` goes wherever the user pointed it.
"""
import json
import os
import re
from typing import Iterator, Tuple

from ._shared import sqlite_rows, walk
from .base import Reader, Source, blob_note, strip_blobs

CHAT_TABLES = ["conversations", "conversations_v2"]

# dirs::data_local_dir() per platform, relative to home, then the product folder.
CLI_DATA_DIRS = (
    (".local", "share"),                     # Linux (XDG_DATA_HOME default)
    ("Library", "Application Support"),      # macOS
    ("AppData", "Local"),                    # Windows
)
CLI_PRODUCTS = ("kiro-cli", "amazon-q")

IDE_DIRS = (
    ("Library", "Application Support", "Kiro"),   # macOS
    (".config", "Kiro"),                          # Linux
    ("AppData", "Roaming", "Kiro"),               # Windows
)

_EXEC_DIR = "414d1636299d2b9e4ce7e17fb11f63e9"      # sha256("KIRO::EXECUTION::SAVES")[:32]
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_SKIP_DIRS = {"snapshots", ".import-staging", "fitted-images", "diagrams"}


def _other(v) -> Iterator[Tuple[str, str]]:
    yield from walk(v, "other")


def _fields(d: dict, kinds: dict) -> Iterator[Tuple[str, str]]:
    """Keys as "other"; a value takes kinds[key] (a kind string or a function), else "other"."""
    for k, v in d.items():
        yield "other", k
        how = kinds.get(k)
        if how is None:
            yield from _other(v)
        elif isinstance(how, str):
            yield from walk(v, how)
        else:
            yield from how(v)


def _each(fn):
    def go(v):
        if isinstance(v, list):
            for x in v:
                yield from (fn(x) if isinstance(x, dict) else _other(x))
        elif isinstance(v, dict):
            yield from fn(v)
        else:
            yield from _other(v)
    return go


# ---------------------------------------------------------------- CLI ConversationState

def _tool_use_result(r: dict):
    return _fields(r, {"content": "tool_result"})


def _user_content(c: dict):
    def body(v):
        if isinstance(v, dict):
            yield from _fields(v, {"prompt": "human", "tool_use_results": _each(_tool_use_result)})
        else:
            yield from walk(v, "human")
    return _fields(c, {"Prompt": body, "CancelledToolUses": body, "ToolUseResults": body})


def _user(m: dict):
    return _fields(m, {"content": _each(_user_content)})


def _assistant(m: dict):
    def body(v):
        if isinstance(v, dict):
            yield from _fields(v, {"content": "assistant", "tool_uses": _each(
                lambda t: _fields(t, {"args": "tool_input", "orig_args": "tool_input"}))})
        else:
            yield from walk(v, "assistant")
    return _fields(m, {"Response": body, "ToolUse": body})


def _entry(e: dict):
    if "message" in e and "user" not in e:          # IDE legacy session history item
        return _fields(e, {"message": _each(_role_message)})
    return _fields(e, {"user": _each(_user), "assistant": _each(_assistant)})


def _transcript(v):
    if isinstance(v, list):
        for s in v:
            if isinstance(s, str):
                yield ("human" if s.startswith(">") else "assistant"), s
            else:
                yield from _other(s)
    else:
        yield from _other(v)


def _summary(v):
    if isinstance(v, list) and v:
        yield from walk(v[0], "assistant")
        for x in v[1:]:
            yield from _other(x)
    else:
        yield from walk(v, "assistant")


_HISTORY = _each(_entry)


def _conversation(st: dict):
    return _fields(st, {
        "history": _HISTORY, "main_history": _HISTORY,
        "next_message": _each(_user), "main_next_message": _each(_user),
        "transcript": _transcript, "main_transcript": _transcript,
        "latest_summary": _summary, "main_latest_summary": _summary,
        "tangent_state": _each(lambda d: _conversation(d)),
        "checkpoint_manager": _each(lambda d: _fields(d, {
            "pending_user_message": "human",
            "checkpoints": _each(lambda c: _fields(c, {"history_snapshot": _HISTORY}))})),
    })


# ---------------------------------------------------------------- session folders

def _payload(p: dict):
    t = p.get("type")
    if t == "user":
        kind = "human" if p.get("source") in (None, "chat", "steer") else "other"
        return _fields(p, {"content": kind})
    if t == "assistant":
        kind = "thinking" if p.get("operationType") == "Reasoning" else "assistant"
        return _fields(p, {"content": kind})
    if t == "tool_call":
        return _fields(p, {"args": "tool_input", "originalArgs": "tool_input"})
    if t == "tool_result":
        return _fields(p, {"content": "tool_result", "dispatchedArgs": "tool_input"})
    if t == "sub_agent_start":
        return _fields(p, {"prompt": "tool_input"})
    if t == "sub_agent_complete":
        return _fields(p, {"response": "tool_result"})
    return _other(p)


def _legacy_block(b: dict, text_kind: str):
    k = b.get("kind")
    if k == "text":
        return _fields(b, {"data": text_kind})
    if k == "toolUse":
        return _fields(b, {"data": _each(lambda d: _fields(d, {"input": "tool_input"}))})
    if k == "toolResult":
        return _fields(b, {"data": _each(lambda d: _fields(d, {"content": "tool_result"}))})
    return _other(b)


def _legacy_line(rec: dict):
    text_kind = {"Prompt": "human", "AssistantMessage": "assistant"}.get(rec.get("kind"), "other")
    return _fields(rec, {"data": _each(lambda d: _fields(d, {
        "content": _each(lambda b: _legacy_block(b, text_kind))}))})


# ---------------------------------------------------------------- IDE legacy

def _role_message(m: dict):
    kind = {"user": "human", "assistant": "assistant"}.get(m.get("role"), "other")

    def content(v):
        if isinstance(v, list):
            for b in v:
                if isinstance(b, dict):
                    yield from _fields(b, {"text": kind})
                else:
                    yield from walk(b, kind)
        else:
            yield from walk(v, kind)
    return _fields(m, {"content": content})


def _action(a: dict):
    t = a.get("actionType")
    if t in ("say", "print", "reasoning"):
        kind = "thinking" if t == "reasoning" else "assistant"
        return _fields(a, {"output": _each(lambda o: _fields(o, {"message": kind}))})
    if t == "userMessage":
        return _fields(a, {"message": "human"})
    if t in ("model", "intentClassification", "retry", "compact"):
        return _other(a)
    return _fields(a, {"input": "tool_input", "output": "tool_result", "errorMessage": "tool_result"})


def _chat_turn(m: dict):
    kind = {"human": "human", "bot": "assistant", "tool": "tool_result"}.get(m.get("role"), "other")
    return _fields(m, {"content": kind})


def _bytes_lists(v):
    """ImageSource::Bytes(Vec<u8>) serializes as {"Bytes": [ints]}: keep a size note instead."""
    if isinstance(v, dict):
        return {k: (blob_note(json.dumps(x)) if k == "Bytes" and isinstance(x, list) else _bytes_lists(x))
                for k, x in v.items()}
    if isinstance(v, list):
        return [_bytes_lists(x) for x in v]
    return v


class KiroReader(Reader):
    name = "kiro"

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        seen = set()

        def src(p):
            real = os.path.realpath(p)
            if real in seen or not os.path.isfile(p):
                return None
            seen.add(real)
            return Source(self.name, os.path.relpath(p, home).replace(os.sep, "/"), p)

        for base in CLI_DATA_DIRS:
            for prod in CLI_PRODUCTS:
                s = src(os.path.join(home, *base, prod, "data.sqlite3"))
                if s:
                    yield s

        for p in self._walk(os.path.join(home, ".kiro", "sessions")):
            if p.endswith((".jsonl", ".json")) or (p.endswith(".txt") and _parent(p) == "tool-outputs"):
                s = src(p)
                if s:
                    yield s

        for parts in IDE_DIRS:
            root = os.path.join(home, *parts, "User", "globalStorage", "kiro.kiroagent")
            for p in self._walk(root):
                rel = os.path.relpath(p, root).split(os.sep)
                f = rel[-1]
                ok = False
                if rel[0] in ("workspace-sessions", "sessions") and f.endswith(".json") \
                        and not f.startswith(("._migration-", ".migrated-")):
                    ok = True
                elif f.endswith(".chat") and _HEX32.match(rel[0]):
                    ok = True
                elif len(rel) == 3 and _HEX32.match(rel[0]) and rel[1] == _EXEC_DIR:
                    ok = True
                if ok:
                    s = src(p)
                    if s:
                        yield s

    @staticmethod
    def _walk(root: str) -> Iterator[str]:
        if not os.path.isdir(root):
            return
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for f in sorted(filenames):
                yield os.path.join(dirpath, f)

    def records(self, src: Source) -> Iterator[dict]:
        p = src.path
        if p.endswith("data.sqlite3"):
            for table, row in sqlite_rows(p, CHAT_TABLES):
                yield dict({"table": table}, **row)
            return
        if p.endswith(".jsonl"):
            yield from super().records(src)
            return
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError:
            return
        if p.endswith(".txt"):
            yield {"type": "tool_output_file", "content": raw}
            return
        try:
            v = json.loads(raw)
        except ValueError:
            yield {"_unparsed": raw}
            return
        yield v if isinstance(v, dict) else {"value": v}

    def structural(self, rec: dict) -> dict:
        return strip_blobs(_bytes_lists(rec))

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if rec.get("table") in CHAT_TABLES:
            return _fields(rec, {"value": _each(_conversation)})
        if isinstance(rec.get("payload"), dict):
            return _fields(rec, {"payload": _payload})
        if rec.get("kind") in ("Prompt", "AssistantMessage", "ToolResults") and "data" in rec:
            return _legacy_line(rec)
        if rec.get("type") == "tool_output_file":
            return _fields(rec, {"content": "tool_result"})
        if isinstance(rec.get("history"), list):
            return _conversation(rec)
        if isinstance(rec.get("actions"), list):
            return _fields(rec, {"actions": _each(_action)})
        if isinstance(rec.get("chat"), list):
            return _fields(rec, {"chat": _each(_chat_turn)})
        return _other(rec)


def _parent(p: str) -> str:
    return os.path.basename(os.path.dirname(p))


READER = KiroReader
