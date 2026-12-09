"""OpenAI Codex CLI (and the Codex IDE extension / app, which share the same store).

Store: `$CODEX_HOME` (default `~/.codex`).
- `sessions/YYYY/MM/DD/rollout-*.jsonl`: one rollout per session, one JSON line per event:
  `{"timestamp", "type", "payload"}` with type `session_meta`, `turn_context`, `response_item`
  (the model conversation: message / reasoning / function_call / custom_tool_call /
  local_shell_call / web_search_call and their `*_output`), `event_msg` (UI events:
  user_message, agent_message, agent_reasoning, exec_command_*, item_completed, ...),
  `compacted`, `world_state`, `token_usage_record`, `retained_context`.
- `archived_sessions/rollout-*.jsonl`: same format, archived sessions.
- `history.jsonl`: prompt history `{"session_id", "ts", "text"}` (text typed by the person).
- `session_index.jsonl`: `{"id", "thread_name", "updated_at"}` (session titles).
- `state_*.sqlite` table `threads` (title, cwd, first user message ...) and
  `memories_*.sqlite` / `goals_*.sqlite` (memory summaries, goal objectives): rows exported.
  `thread_history_*.sqlite` is a projection of the rollouts (same items) and is not exported;
  `logs_*.sqlite` is client telemetry and is not exported.

Record shapes verified against 150 real rollouts (Codex 2026 builds) plus the older event names
from the openai/codex source (codex-rs/protocol/src/protocol.rs, models.rs).
"""
import os
import re
from typing import Iterator, Tuple

from .base import Reader, Source
from ._shared import sqlite_rows, walk

# Text Codex injects into "user" messages itself: not typed by the person.
_INJECTED = re.compile(r"\s*(<environment_context|<user_instructions|<turn_aborted|<user_shell_command|"
                       r"# AGENTS\.md instructions|<permissions instructions|<collaboration_mode|<skill)")

_DB_TABLES = {
    "state": ["threads", "thread_sections", "projects", "project_roots", "thread_attachments"],
    "memories": ["stage1_outputs"],
    "goals": ["thread_goals"],
    "queue": ["queued_items"],
}
_DB = re.compile(r"(state|memories|goals|queue)_\d+\.sqlite\Z")


def _content_texts(content, kind):
    """Message content parts: text parts get `kind`, everything else is other."""
    if isinstance(content, str):
        yield kind, content
        return
    for part in content if isinstance(content, list) else [content]:
        if not isinstance(part, dict):
            yield from walk(part, kind)
            continue
        for k, v in part.items():
            yield "other", k
            if k == "text" and isinstance(v, str):
                yield (("other" if kind == "human" and _INJECTED.match(v) else kind), v)
            else:
                yield from walk(v, "other")


def _rest(d: dict, done) -> Iterator[Tuple[str, str]]:
    for k, v in d.items():
        if k not in done:
            yield "other", k
            yield from walk(v, "other")


def _response_item(p: dict) -> Iterator[Tuple[str, str]]:
    t = p.get("type")
    if t == "message":
        role = p.get("role")
        kind = {"user": "human", "assistant": "assistant"}.get(role, "other")
        yield "other", "content"
        yield from _content_texts(p.get("content"), kind)
        yield from _rest(p, {"content"})
    elif t == "reasoning":
        for k in ("summary", "content"):
            if k in p:
                yield "other", k
                yield from walk(p[k], "thinking")
        yield from _rest(p, {"summary", "content"})
    elif t in ("function_call", "custom_tool_call", "local_shell_call", "web_search_call",
               "tool_search_call", "image_generation_call"):
        keys = {"arguments", "input", "action", "query"}
        for k in keys & set(p):
            yield "other", k
            yield from walk(p[k], "tool_input")
        yield from _rest(p, keys)
    elif t and t.endswith("_output"):
        if "output" in p:
            yield "other", "output"
            yield from walk(p["output"], "tool_result")
        yield from _rest(p, {"output"})
    else:
        yield from walk(p, "other")


# event_msg payload type -> {field: kind}
_EVENT_FIELDS = {
    "user_message": {"message": "human"},
    "agent_message": {"message": "assistant"},
    "agent_message_delta": {"delta": "assistant"},
    "agent_reasoning": {"text": "thinking"},
    "agent_reasoning_delta": {"delta": "thinking"},
    "agent_reasoning_raw_content": {"text": "thinking"},
    "agent_reasoning_raw_content_delta": {"delta": "thinking"},
    "agent_reasoning_section_break": {},
    "task_complete": {"last_agent_message": "assistant"},
    "exec_command_begin": {"command": "tool_input", "parsed_cmd": "tool_input"},
    "exec_command_output_delta": {"chunk": "tool_result"},
    "exec_command_end": {"command": "tool_input", "parsed_cmd": "tool_input", "stdout": "tool_result",
                         "stderr": "tool_result", "aggregated_output": "tool_result",
                         "formatted_output": "tool_result"},
    "mcp_tool_call_begin": {"invocation": "tool_input"},
    "mcp_tool_call_end": {"invocation": "tool_input", "result": "tool_result"},
    "web_search_begin": {"query": "tool_input"},
    "web_search_end": {"query": "tool_input", "action": "tool_input"},
    "patch_apply_begin": {"changes": "tool_input"},
    "patch_apply_end": {"stdout": "tool_result", "stderr": "tool_result", "changes": "tool_input"},
    "view_image_tool_call": {"path": "tool_input"},
    "plan_update": {"plan": "assistant", "explanation": "assistant"},
}

# item_completed / item_started item type -> {field: kind}
_ITEM_FIELDS = {
    "UserMessage": {"content": "human"},
    "AgentMessage": {"content": "assistant"},
    "Reasoning": {"summary_text": "thinking", "raw_content": "thinking"},
    "CommandExecution": {"command": "tool_input", "parsed_cmd": "tool_input",
                         "aggregated_output": "tool_result"},
    "FileChange": {"changes": "tool_input", "stdout": "tool_result", "stderr": "tool_result"},
    "McpToolCall": {"arguments": "tool_input", "result": "tool_result", "error": "tool_result"},
    "WebSearch": {"query": "tool_input", "action": "tool_input"},
    "Extension": {"query": "tool_input", "action": "tool_input", "results": "tool_result"},
    "Plan": {"text": "assistant"},
}


def _fields(d: dict, fields: dict) -> Iterator[Tuple[str, str]]:
    for k, v in d.items():
        yield "other", k
        kind = fields.get(k, "other")
        if k == "content" and kind in ("human", "assistant"):
            yield from _content_texts(v, kind)
        else:
            yield from walk(v, kind)


class CodexReader(Reader):
    name = "codex"

    def root(self) -> str:
        env = os.environ.get("CODEX_HOME")
        # CODEX_HOME applies only to the real home; a fixture home is self-contained.
        if env and os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~")):
            return env
        return os.path.join(self.home, ".codex")

    def sources(self) -> Iterator[Source]:
        root = self.root()
        if not os.path.isdir(root):
            return
        for sub in ("sessions", "archived_sessions"):
            base = os.path.join(root, sub)
            for dirpath, dirnames, files in os.walk(base):
                dirnames.sort()
                for f in sorted(files):
                    if f.endswith(".jsonl"):
                        p = os.path.join(dirpath, f)
                        yield Source(self.name, os.path.relpath(p, root).replace(os.sep, "/"), p)
        try:
            top = sorted(os.listdir(root))
        except OSError:
            return
        for f in top:
            p = os.path.join(root, f)
            if f in ("history.jsonl", "session_index.jsonl") or _DB.match(f):
                if os.path.isfile(p):
                    yield Source(self.name, f, p)

    def records(self, src: Source) -> Iterator[dict]:
        m = _DB.match(os.path.basename(src.path))
        if m:
            for table, row in sqlite_rows(src.path, _DB_TABLES[m.group(1)]):
                yield {"table": table, "row": row}
            return
        yield from super().records(src)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if "table" in rec and "row" in rec:  # sqlite row
            row = rec["row"] if isinstance(rec["row"], dict) else {}
            human = {"first_user_message", "objective", "payload_json"} & set(row)
            yield "other", "table"
            yield "other", str(rec["table"])
            yield "other", "row"
            yield from _fields(row, {k: "human" for k in human})
            return
        if "session_id" in rec and "text" in rec and "type" not in rec:  # history.jsonl
            yield from _fields(rec, {"text": "human"})
            return
        t = rec.get("type")
        p = rec.get("payload")
        if not isinstance(p, dict):
            yield from walk(rec, "other")
            return
        yield from _rest(rec, {"payload"})
        yield "other", "payload"
        if t == "response_item":
            yield from _response_item(p)
        elif t == "event_msg":
            et = p.get("type")
            if et in ("item_completed", "item_started", "item_updated") and isinstance(p.get("item"), dict):
                item = p["item"]
                yield from _rest(p, {"item"})
                yield "other", "item"
                yield from _fields(item, _ITEM_FIELDS.get(item.get("type"), {}))
            else:
                yield from _fields(p, _EVENT_FIELDS.get(et, {}))
        elif t == "compacted":
            for k, v in p.items():
                yield "other", k
                if k == "message":
                    yield from walk(v, "assistant")
                elif k == "replacement_history" and isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            yield from _response_item(item)
                        else:
                            yield from walk(item, "other")
                else:
                    yield from walk(v, "other")
        else:
            yield from walk(p, "other")


READER = CodexReader
