"""Continue (continue.dev): the VS Code / JetBrains extension and the `cn` CLI.

Store, verified against continuedev/continue main @ 5522c6f (2026-07-21, after v2.1.0-vscode):
- core/util/paths.ts: `getContinueGlobalPath()` is `$CONTINUE_GLOBAL_DIR` or `~/.continue`
  (`os.homedir()`, so `%USERPROFILE%\\.continue` on Windows; same on every OS);
  `getSessionFilePath(id)` = `<global>/sessions/<sessionId>.json`, `getSessionsListPath()` =
  `<global>/sessions/sessions.json` (the index: sessionId, title, dateCreated, workspaceDirectory;
  not exported, the session files hold the same).
- core/util/history.ts writes each session with `JSON.stringify(session, undefined, 2)`.
- extensions/cli/src/session.ts (`cn`): same folder (`$CONTINUE_GLOBAL_DIR` or `~/.continue`),
  same `<sessionId>.json` and `Session` shape; system messages are dropped and a user turn's
  `editorState` is set to its message content before saving.
- core/index.d.ts: `Session {sessionId, title, workspaceDirectory, history: ChatHistoryItem[], mode?,
  chatModelTitle?, usage?}`; `ChatHistoryItem {message, contextItems, editorState?, modifiers?,
  promptLogs?, toolCallStates?, isGatheringContext?, reasoning?, appliedRules?, conversationSummary?}`;
  `ChatMessage` by role: user {content: string | [{type:"text",text} | {type:"imageUrl",imageUrl:{url}}]},
  assistant {content, toolCalls?: [{id, type, function:{name, arguments}}]}, thinking {content,
  signature?, redactedThinking?, reasoning_details?}, tool {content, toolCallId}, system {content};
  `ToolCallState {toolCallId, toolCall, status, parsedArgs, processedArgs?, output?: ContextItem[],
  tool?, mcpUiState?}`; `ContextItem {content, name, description, uri?, ...}`; `PromptLog
  {modelTitle, modelProvider, prompt, completion}`.

Records per session file: first the session without its history (`{"type": "session", ...}`), then
one `{"type": "history", "index": i, "item": <ChatHistoryItem>}` per turn. A file whose `history`
is not a list (pre-1.0 Python-server sessions) is exported whole as one record, all "other".

Kinds: user content and the typed `editorState` (TipTap JSON in the IDE, plain content in the CLI)
-> human; assistant content and `conversationSummary` -> assistant; thinking content and
`reasoning.text` -> thinking; tool-call `arguments`, `parsedArgs`, `processedArgs` -> tool_input;
tool message content, tool-call `output` and attached `contextItems` (files, URLs, terminal: not typed
by the person) -> tool_result; `promptLogs[].completion` -> assistant, `prompt` (the whole
assembled prompt, system text and files included) -> other. Everything else "other".

Not exported: `~/.continue/dev_data/` (local telemetry: per-call prompt/completion copies of the same
chats, autocomplete prefixes, token counts), `index/` (codebase index), config files and logs.
A `CONTINUE_GLOBAL_DIR` override is honoured only when reading the real home directory.
"""
import json
import os
from typing import Iterator, Tuple

from .base import Reader, Source, strip_blobs
from ._shared import walk

_MSG_KIND = {"user": "human", "assistant": "assistant", "thinking": "thinking", "tool": "tool_result"}


def _content(v, kind) -> Iterator[Tuple[str, str]]:
    """MessageContent: a string, or parts where only `text` carries the message's kind."""
    if isinstance(v, list):
        for p in v:
            if isinstance(p, dict):
                for k, x in p.items():
                    yield "other", k
                    yield from walk(x, kind if k == "text" else "other")
            else:
                yield from walk(p, kind)
    else:
        yield from walk(v, kind)


def _tool_call(tc) -> Iterator[Tuple[str, str]]:
    if not isinstance(tc, dict):
        yield from walk(tc, "other")
        return
    for k, v in tc.items():
        yield "other", k
        if k == "function" and isinstance(v, dict):
            for k2, x in v.items():
                yield "other", k2
                yield from walk(x, "tool_input" if k2 == "arguments" else "other")
        else:
            yield from walk(v, "other")


def _message(m) -> Iterator[Tuple[str, str]]:
    if not isinstance(m, dict):
        yield from walk(m, "other")
        return
    kind = _MSG_KIND.get(m.get("role"), "other")
    for k, v in m.items():
        yield "other", k
        if k == "content":
            yield from _content(v, kind)
        elif k == "toolCalls" and isinstance(v, list):
            for tc in v:
                yield from _tool_call(tc)
        else:
            yield from walk(v, "other")


def _context_items(v, kind="tool_result") -> Iterator[Tuple[str, str]]:
    for ci in (v if isinstance(v, list) else [v]):
        if isinstance(ci, dict):
            for k, x in ci.items():
                yield "other", k
                yield from walk(x, kind if k == "content" else "other")
        else:
            yield from walk(ci, "other")


def _editor_state(v) -> Iterator[Tuple[str, str]]:
    """TipTap doc: only `text` values were typed. A bare string or content parts (CLI) likewise."""
    if isinstance(v, str):
        yield "human", v
    elif isinstance(v, list):
        for x in v:
            yield from _editor_state(x)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            if k == "text" and isinstance(x, str):
                yield "human", x
            elif k in ("content", "text"):
                yield from _editor_state(x)
            else:
                yield from walk(x, "other")


def _tool_states(v) -> Iterator[Tuple[str, str]]:
    for st in (v if isinstance(v, list) else [v]):
        if not isinstance(st, dict):
            yield from walk(st, "other")
            continue
        for k, x in st.items():
            yield "other", k
            if k == "toolCall":
                yield from _tool_call(x)
            elif k in ("parsedArgs", "processedArgs"):
                yield from walk(x, "tool_input")
            elif k == "output":
                yield from _context_items(x)
            elif k == "mcpUiState":
                yield from walk(x, "tool_result")
            else:
                yield from walk(x, "other")


def _item(it) -> Iterator[Tuple[str, str]]:
    if not isinstance(it, dict):
        yield from walk(it, "other")
        return
    for k, v in it.items():
        yield "other", k
        if k == "message":
            yield from _message(v)
        elif k == "contextItems":
            yield from _context_items(v)
        elif k == "editorState":
            yield from _editor_state(v)
        elif k == "toolCallStates":
            yield from _tool_states(v)
        elif k == "reasoning" and isinstance(v, dict):
            for k2, x in v.items():
                yield "other", k2
                yield from walk(x, "thinking" if k2 == "text" else "other")
        elif k == "conversationSummary":
            yield from walk(v, "assistant")
        elif k == "promptLogs" and isinstance(v, list):
            for pl in v:
                if isinstance(pl, dict):
                    for k2, x in pl.items():
                        yield "other", k2
                        yield from walk(x, "assistant" if k2 == "completion" else "other")
                else:
                    yield from walk(pl, "other")
        else:
            yield from walk(v, "other")


def _scrub_thinking(v):
    if isinstance(v, list):
        return [_scrub_thinking(x) for x in v]
    if isinstance(v, dict):
        return {k: ("" if k == "redactedThinking" and isinstance(x, str) else _scrub_thinking(x)) for k, x in v.items()}
    return v


class ContinueReader(Reader):
    name = "continue"

    def _root(self) -> str:
        env = os.environ.get("CONTINUE_GLOBAL_DIR")
        if env and os.path.abspath(self.home) == os.path.abspath(os.path.expanduser("~")):
            return os.path.abspath(env)
        return os.path.join(os.path.abspath(self.home), ".continue")

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        root = self._root()
        d = os.path.join(root, "sessions")
        try:
            names = sorted(os.listdir(d))
        except OSError:
            return
        for f in names:
            p = os.path.join(d, f)
            if f.endswith(".json") and f != "sessions.json" and os.path.isfile(p):
                rel = os.path.relpath(p, home).replace(os.sep, "/")
                if rel.startswith("../"):
                    rel = ".continue/sessions/" + f
                yield Source(self.name, rel, p)

    def records(self, src: Source) -> Iterator[dict]:
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            try:
                with open(src.path, encoding="utf-8", errors="replace") as fh:
                    yield {"_unparsed": fh.read()}
            except OSError:
                pass
            return
        if not isinstance(data, dict) or not isinstance(data.get("history"), list):
            yield data if isinstance(data, dict) else {"_value": data}
            return
        head = {"type": "session"}
        head.update((k, v) for k, v in data.items() if k != "history")
        yield head
        for i, it in enumerate(data["history"]):
            yield {"type": "history", "index": i, "item": it}

    def structural(self, rec: dict) -> dict:
        return _scrub_thinking(strip_blobs(rec))

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if rec.get("type") == "history" and "item" in rec:
            for k, v in rec.items():
                yield "other", k
                if k == "item":
                    yield from _item(v)
                else:
                    yield from walk(v, "other")
            return
        yield from walk(rec, "other")


READER = ContinueReader
