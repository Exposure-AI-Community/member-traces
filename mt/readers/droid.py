"""Factory Droid CLI (npm @factory/cli, binary `droid`).

Store, verified against @factory/droid-sdk 0.11 (`listSessions`, src/session-discovery.ts) and the
@factory/cli-linux-x64 1.30.0 binary:
- `~/.factory/sessions/<uuid>.jsonl`                      legacy flat layout
- `~/.factory/sessions/-<cwd with / as ->/<uuid>.jsonl`   one folder per project
- `~/.factory/sessions/btw/<uuid>.jsonl`                  /btw side chats
Next to each transcript: `<uuid>.settings.json` (tags, model; not read here) and `.favorites`.

Transcript lines: first `{"type":"session_start", sessionId, title, owner, cwd, ...}`, then
`{"type":"message", id, timestamp, seq?, parentId?, message:{role, visibility?, content}}` where content
is a string or Anthropic-style blocks (text, tool_use{input}, tool_result{content}, thinking{thinking,
signature}, redacted_thinking{data}, image{source}); plus `compaction_state{summaryText}`,
`todo_state{todos}` and others, kept as "other" unless listed.
"""
import os
from typing import Iterator, Tuple

from .base import Reader, Source, leaves


def _tagged(v, kind) -> Iterator[Tuple[str, str]]:
    if isinstance(v, str):
        yield kind, v
    elif isinstance(v, list):
        for x in v:
            yield from _tagged(x, kind)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from _tagged(x, kind)


def _other(v) -> Iterator[Tuple[str, str]]:
    for s in leaves(v):
        yield "other", s


def _block(b, text_kind) -> Iterator[Tuple[str, str]]:
    if not isinstance(b, dict):
        yield from _tagged(b, text_kind)
        return
    t = b.get("type")
    field_kind = {
        "text": {"text": text_kind},
        "tool_use": {"input": "tool_input"},
        "tool_result": {"content": "tool_result"},
        "thinking": {"thinking": "thinking"},
    }.get(t, {})
    for k, v in b.items():
        yield "other", k
        kind = field_kind.get(k)
        if kind:
            yield from _tagged(v, kind)
        else:
            yield from _other(v)


def _message(m) -> Iterator[Tuple[str, str]]:
    if not isinstance(m, dict):
        yield from _other(m)
        return
    role = m.get("role")
    text_kind = {"user": "human", "assistant": "assistant"}.get(role, "other")
    for k, v in m.items():
        yield "other", k
        if k == "content":
            if isinstance(v, list):
                for b in v:
                    yield from _block(b, text_kind)
            else:
                yield from _tagged(v, text_kind)
        else:
            yield from _other(v)


class DroidReader(Reader):
    name = "droid"

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        root = os.path.join(home, ".factory", "sessions")
        if not os.path.isdir(root):
            return
        found = []
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            dirnames.sort()
            for f in sorted(filenames):
                if f.endswith(".jsonl"):
                    p = os.path.join(dirpath, f)
                    if os.path.isfile(p):
                        found.append(p)
        for p in found:
            yield Source(self.name, os.path.relpath(p, home).replace(os.sep, "/"), p)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t = rec.get("type")
        for k, v in rec.items():
            yield "other", k
            if t == "message" and k == "message":
                yield from _message(v)
            elif t == "compaction_state" and k == "summaryText":
                yield from _tagged(v, "assistant")
            else:
                yield from _other(v)


READER = DroidReader
