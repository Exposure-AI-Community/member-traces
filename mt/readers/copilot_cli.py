"""GitHub Copilot CLI (npm @github/copilot).

Store, verified against the published packages (see tests/test_readers_copilot_cli.py for shapes):
- `~/.copilot/session-state/<id>/events.jsonl`: current format (session events, one per line:
  `{type, id, timestamp, parentId, data, ...}`; schema `schemas/session-events.schema.json` in the
  bundled package of @github/copilot 1.0.x). Predecessor journals, if any, sit next to it as
  `events*.jsonl` ("numbered predecessor filename in the same session directory").
- `~/.copilot/session-state/<id>.jsonl`: the same events, flat, as written by 0.0.342 (2025-10-15).
- `~/.copilot/history-session-state/session_<id>_<ms>.json`: legacy (before 0.0.342), one object
  `{sessionId, startTime, chatMessages: [OpenAI chat messages], timeline: [entries], selectedModel}`.
Versions up to 0.0.34x put `.copilot` under $XDG_STATE_HOME (sessions) or $XDG_CONFIG_HOME when set;
1.0.x migrates them into ~/.copilot. COPILOT_HOME overrides ~/.copilot. Those are honoured only when
they point inside `home`, so a fixture home is never mixed with the real one.
"""
import json
import os
from typing import Iterator, Tuple

from .base import Reader, Source, leaves, strip_blobs

# event type -> {data field -> kind}; every other string is "other".
_EVENT_FIELDS = {
    "user.message": {"content": "human", "transformedContent": "human"},
    "user_input.requested": {"question": "assistant", "choices": "assistant"},
    "user_input.completed": {"answer": "human"},
    "elicitation.requested": {"message": "assistant"},
    "elicitation.completed": {"content": "human"},
    "human_response.recorded": {"response": "human"},
    "command.queued": {"command": "human"},
    "command.execute": {"command": "human", "args": "human"},
    "exit_plan_mode.requested": {"planContent": "assistant", "summary": "assistant"},
    "exit_plan_mode.completed": {"feedback": "human"},
    "assistant.message": {"content": "assistant", "reasoningText": "thinking",
                          "toolRequests": "tool_input"},
    "assistant.message_delta": {"deltaContent": "assistant"},
    "assistant.intent": {"intent": "assistant"},
    "assistant.reasoning": {"content": "thinking"},
    "assistant.reasoning_delta": {"deltaContent": "thinking"},
    "assistant.tool_call_delta": {"inputDelta": "tool_input"},
    "assistant.fusion_phase_completed": {"content": "assistant"},
    "session.compaction_complete": {"summaryContent": "assistant"},
    "session.task_complete": {"summary": "assistant"},
    "session.handoff": {"summary": "assistant"},
    "tool.user_requested": {"arguments": "tool_input"},
    "tool.execution_start": {"arguments": "tool_input"},
    "program.tool_execution_start": {"arguments": "tool_input"},
    "external_tool.requested": {"arguments": "tool_input"},
    "tool.execution_complete": {"result": "tool_result", "error": "tool_result"},
    "program.tool_execution_complete": {"result": "tool_result", "error": "tool_result"},
    "tool.shell_output": {"text": "tool_result"},
    "tool.execution_progress": {"progressMessage": "tool_result"},
    "mcp_app.tool_call_complete": {"arguments": "tool_input", "result": "tool_result",
                                   "error": "tool_result"},
    "hook.start": {"input": "tool_input"},
    "hook.end": {"output": "tool_result", "error": "tool_result"},
}

# Legacy chatMessages role -> kind of its content.
_ROLE_KIND = {"user": "human", "assistant": "assistant", "tool": "tool_result", "function": "tool_result"}
# Legacy timeline entry type -> {field -> kind}.
_TIMELINE_FIELDS = {
    "user": {"text": "human"},
    "copilot": {"text": "assistant"},
    "tool_call_requested": {"arguments": "tool_input", "intentionSummary": "assistant",
                            "partialOutput": "tool_result"},
    "tool_call_completed": {"arguments": "tool_input", "intentionSummary": "assistant",
                            "result": "tool_result"},
}

_OPAQUE = {"encryptedContent", "reasoningOpaque"}


def _tagged(v, kind) -> Iterator[Tuple[str, str]]:
    """Strings under v get `kind`; dict keys stay "other"."""
    if isinstance(v, str):
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from _tagged(x, kind)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from _tagged(x, kind)


def _fields(obj: dict, table: dict) -> Iterator[Tuple[str, str]]:
    for k, v in obj.items():
        yield "other", k
        kind = table.get(k)
        if kind:
            yield from _tagged(v, kind)
        else:
            for s in leaves(v):
                yield "other", s


def _empty_opaque(v):
    if isinstance(v, list):
        return [_empty_opaque(x) for x in v]
    if isinstance(v, dict):
        return {k: ("" if k in _OPAQUE and isinstance(x, str) else _empty_opaque(x)) for k, x in v.items()}
    return v


class CopilotCliReader(Reader):
    name = "copilot-cli"

    def _roots(self):
        home = os.path.abspath(self.home)
        roots = [os.path.join(home, ".copilot")]
        env = os.environ
        for var, sub in (("COPILOT_HOME", ""), ("XDG_STATE_HOME", ".copilot"), ("XDG_CONFIG_HOME", ".copilot")):
            v = env.get(var)
            if v and os.path.isabs(v):
                roots.append(os.path.join(v, sub) if sub else v)
        # Common XDG defaults of the 0.0.x releases.
        roots += [os.path.join(home, ".local", "state", ".copilot"), os.path.join(home, ".config", ".copilot")]
        seen, out = set(), []
        for r in roots:
            r = os.path.abspath(r)
            if r in seen or not (r == home or r.startswith(home + os.sep)) or not os.path.isdir(r):
                continue
            seen.add(r)
            out.append(r)
        return out

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        seen = set()
        for root in self._roots():
            for path in self._root_files(root):
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                yield Source(self.name, os.path.relpath(path, home).replace(os.sep, "/"), path)

    @staticmethod
    def _listdir(d):
        try:
            return sorted(os.listdir(d))
        except OSError:
            return []

    def _root_files(self, root):
        state = os.path.join(root, "session-state")
        for name in self._listdir(state):
            p = os.path.join(state, name)
            if os.path.isdir(p):
                for f in self._listdir(p):
                    fp = os.path.join(p, f)
                    if f.startswith("events") and f.endswith(".jsonl") and os.path.isfile(fp):
                        yield fp
            elif name.endswith(".jsonl") and os.path.isfile(p):
                yield p
        legacy = os.path.join(root, "history-session-state")
        for name in self._listdir(legacy):
            p = os.path.join(legacy, name)
            if name.endswith(".json") and os.path.isfile(p):
                yield p

    def records(self, src: Source) -> Iterator[dict]:
        if not src.path.endswith(".json"):
            yield from super().records(src)
            return
        with open(src.path, encoding="utf-8", errors="replace") as fh:
            try:
                obj = json.load(fh)
            except ValueError:
                fh.seek(0)
                yield {"_unparsed": fh.read()}
                return
        if isinstance(obj, list):
            for x in obj:
                yield x if isinstance(x, dict) else {"_value": x}
        elif isinstance(obj, dict):
            yield obj
        else:
            yield {"_value": obj}

    def structural(self, rec: dict) -> dict:
        return strip_blobs(_empty_opaque(rec))

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if "chatMessages" in rec or "timeline" in rec:
            yield from self._legacy_texts(rec)
            return
        table = _EVENT_FIELDS.get(rec.get("type")) if isinstance(rec.get("type"), str) else None
        for k, v in rec.items():
            yield "other", k
            if k == "data" and isinstance(v, dict) and table:
                yield from _fields(v, table)
            else:
                for s in leaves(v):
                    yield "other", s

    def _legacy_texts(self, rec):
        for k, v in rec.items():
            yield "other", k
            if k == "chatMessages" and isinstance(v, list):
                for m in v:
                    if not isinstance(m, dict):
                        yield from (("other", s) for s in leaves(m))
                        continue
                    kind = _ROLE_KIND.get(m.get("role"))
                    table = {"tool_calls": "tool_input", "function_call": "tool_input"}
                    if kind:
                        table["content"] = kind
                    if m.get("role") == "assistant":
                        table["refusal"] = "assistant"
                    yield from _fields(m, table)
            elif k == "timeline" and isinstance(v, list):
                for e in v:
                    if not isinstance(e, dict):
                        yield from (("other", s) for s in leaves(e))
                        continue
                    yield from _fields(e, _TIMELINE_FIELDS.get(e.get("type"), {}))
            else:
                for s in leaves(v):
                    yield "other", s


READER = CopilotCliReader
