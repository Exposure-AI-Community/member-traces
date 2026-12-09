"""Pi coding agent (github.com/badlogic/pi-mono, packages/coding-agent).

Verified from the source (main, 2026-12-09) and the shape (field names only) of real sessions:
- config.ts: agent dir `~/.pi/agent` (`CONFIG_DIR_NAME` ".pi"), sessions in `<agent dir>/sessions`.
- core/session-manager.ts `getDefaultSessionDirPath`: one folder per cwd, `--<cwd with / -> ->--`,
  each session a JSONL file. Line 1 is the `session` header, then entries: message,
  thinking_level_change, model_change, usage, compaction, branch_summary, custom, custom_message,
  context_edit, label, session_info.
- `message.message` is an AgentMessage: packages/ai/src/types.ts (system, user, assistant, toolResult;
  content blocks text / thinking / image / toolCall) and core/messages.ts (bashExecution, custom,
  branchSummary, compactionSummary).
"""
import os
from typing import Iterator, Tuple

from .base import Reader, Source, strip_blobs

OPAQUE = {"thinkingSignature", "thoughtSignature"}   # provider replay blobs, not text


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


def _fields(d: dict, kinds: dict, default="other") -> Iterator[Tuple[str, str]]:
    for k, x in d.items():
        yield "other", k
        yield from _walk(x, kinds.get(k, default))


def _content(content, text_kind) -> Iterator[Tuple[str, str]]:
    """A message `content`: a string or a list of text / thinking / image / toolCall blocks."""
    if not isinstance(content, list):
        yield from _walk(content, text_kind)
        return
    for b in content:
        if not isinstance(b, dict):
            yield from _walk(b, text_kind)
            continue
        t = b.get("type")
        if t == "text":
            yield from _fields(b, {"text": text_kind})
        elif t == "thinking":
            yield from _fields(b, {"thinking": "thinking"})
        elif t == "toolCall":
            yield from _fields(b, {"arguments": "tool_input", "name": "tool_input"})
        else:
            yield from _walk(b, "other")


class PiReader(Reader):
    name = "pi"

    def root(self) -> str:
        return os.path.join(self.home, ".pi", "agent", "sessions")

    def sources(self) -> Iterator[Source]:
        root = self.root()
        if not os.path.isdir(root):
            return
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                if fn.endswith(".jsonl"):
                    p = os.path.join(dirpath, fn)
                    yield Source(self.name, "sessions/" + os.path.relpath(p, root).replace(os.sep, "/"), p)

    def structural(self, rec: dict) -> dict:
        return strip_blobs(_blank_opaque(rec))

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t = rec.get("type")
        for k, v in rec.items():
            yield "other", k
            if t == "message" and k == "message" and isinstance(v, dict):
                yield from self._message(v)
            elif t in ("compaction", "branch_summary") and k == "summary":
                yield from _walk(v, "assistant")
            elif t == "custom_message" and k == "content":
                yield from _content(v, "other")
            elif t == "context_edit" and k == "replacement" and isinstance(v, dict):
                for kk, vv in v.items():
                    yield "other", kk
                    yield from (_content(vv, "other") if kk == "content" else _walk(vv, "other"))
            else:
                yield from _walk(v, "other")

    def _message(self, m: dict) -> Iterator[Tuple[str, str]]:
        role = m.get("role")
        if role == "user":
            return self._with_content(m, "human")
        if role == "assistant":
            return self._with_content(m, "assistant")
        if role == "toolResult":
            return self._with_content(m, "tool_result", {"details": "tool_result", "toolName": "tool_input"})
        if role == "bashExecution":
            return _fields(m, {"command": "tool_input", "output": "tool_result"})
        if role in ("branchSummary", "compactionSummary"):
            return _fields(m, {"summary": "assistant"})
        return self._with_content(m, "other")   # system, custom, anything newer

    def _with_content(self, m, text_kind, extra=None) -> Iterator[Tuple[str, str]]:
        extra = extra or {}
        for k, v in m.items():
            yield "other", k
            if k == "content":
                yield from _content(v, text_kind)
            else:
                yield from _walk(v, extra.get(k, "other"))


def _blank_opaque(v):
    if isinstance(v, list):
        return [_blank_opaque(x) for x in v]
    if isinstance(v, dict):
        return {k: ("" if k in OPAQUE and isinstance(x, str) else _blank_opaque(x)) for k, x in v.items()}
    return v


READER = PiReader
