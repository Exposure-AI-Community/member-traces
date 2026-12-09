"""Gemini CLI (google-gemini/gemini-cli).

Store: `~/.gemini/tmp/<project>/` where <project> is a SHA-256 of the project path (older builds)
or a short project name (newer builds, from the project registry).
- `chats/session-*.jsonl` (current) and `chats/session-*.json` (older), subagent sessions nested
  as `chats/<parent-session-id>/*.jsonl`. JSONL lines are message records
  `{id, timestamp, type: user|gemini|info|error|warning, content, displayContent, thoughts,
  toolCalls, tokens, model}` or the control records `{"$set": {...}}`, `{"$patch": {...}}`,
  `{"$rewindTo": id}` and partial metadata `{sessionId, projectHash, startTime, ...}`.
  A `.json` file holds one ConversationRecord `{sessionId, ..., messages: [...]}`; it is
  yielded as a header record followed by one record per message (same shape as the JSONL).
- `logs.json`: list of `{sessionId, messageId, type: "user", message, timestamp}`, the person's
  prompts; one record per entry.
- `checkpoint-*.json`: `/chat save` checkpoints, a list of `{role, parts}` (or `{history: [...]}`);
  one record per Content.

Shapes verified from the gemini-cli source on main (packages/core/src/services/
chatRecordingService.ts, chatRecordingTypes.ts, core/logger.ts, config/storage.ts), 2026-12.
Gemini CLI is not used on the machine this was written on, so no real files were checked.
`GEMINI_CLI_HOME` is not honoured (the reader is given the home directory).
"""
import json
import os
from typing import Iterator, Tuple

from .base import Reader, Source
from ._shared import walk

_MSG_KIND = {"user": "human", "gemini": "assistant", "model": "assistant"}


def _parts(content, kind) -> Iterator[Tuple[str, str]]:
    """A PartListUnion: string, Part, or list of either."""
    if isinstance(content, str):
        yield kind, content
        return
    if isinstance(content, list):
        for p in content:
            yield from _parts(p, kind)
        return
    if not isinstance(content, dict):
        yield from walk(content, "other")
        return
    thought = content.get("thought") is True
    for k, v in content.items():
        yield "other", k
        if k == "text":
            yield from walk(v, "thinking" if thought and kind == "assistant" else kind)
        elif k == "functionCall":
            yield from _call(v)
        elif k == "functionResponse":
            yield from _keyed(v, {"response": "tool_result", "parts": "tool_result"})
        elif k in ("executableCode",):
            yield from walk(v, "tool_input")
        elif k in ("codeExecutionResult",):
            yield from walk(v, "tool_result")
        else:
            yield from walk(v, "other")


def _call(v) -> Iterator[Tuple[str, str]]:
    yield from _keyed(v, {"args": "tool_input"}) if isinstance(v, dict) else walk(v, "other")


def _keyed(d, fields) -> Iterator[Tuple[str, str]]:
    if not isinstance(d, dict):
        yield from walk(d, "other")
        return
    for k, v in d.items():
        yield "other", k
        yield from walk(v, fields.get(k, "other"))


def _tool_calls(v) -> Iterator[Tuple[str, str]]:
    if not isinstance(v, list):
        yield from walk(v, "other")
        return
    for tc in v:
        if not isinstance(tc, dict):
            yield from walk(tc, "other")
            continue
        for k, x in tc.items():
            yield "other", k
            if k == "args":
                yield from walk(x, "tool_input")
            elif k in ("result", "resultDisplay"):
                yield from walk(x, "tool_result")
            else:
                yield from walk(x, "other")


def _message(m: dict, kind=None) -> Iterator[Tuple[str, str]]:
    kind = kind or _MSG_KIND.get(m.get("type") or m.get("role"), "other")
    for k, v in m.items():
        yield "other", k
        if k in ("content", "displayContent", "parts"):
            yield from _parts(v, kind)
        elif k == "thoughts":
            yield from walk(v, "thinking")
        elif k == "toolCalls":
            yield from _tool_calls(v)
        elif k == "messages" and isinstance(v, list):
            for x in v:
                yield from (_message(x) if isinstance(x, dict) else walk(x, "other"))
        elif k == "updates" and isinstance(v, list):
            for x in v:
                yield from (_message(x, kind) if isinstance(x, dict) else walk(x, "other"))
        elif k == "message" and kind == "human":
            yield from walk(v, "human")
        elif k in ("$set", "$patch") and isinstance(v, dict):
            yield from _message(v, kind)
        else:
            yield from walk(v, "other")


class GeminiCliReader(Reader):
    name = "gemini-cli"

    def sources(self) -> Iterator[Source]:
        tmp = os.path.join(self.home, ".gemini", "tmp")
        try:
            projects = sorted(os.listdir(tmp))
        except OSError:
            return
        for proj in projects:
            pdir = os.path.join(tmp, proj)
            if not os.path.isdir(pdir):
                continue
            for f in sorted(os.listdir(pdir)):
                if f == "logs.json" or (f.startswith("checkpoint-") and f.endswith(".json")):
                    p = os.path.join(pdir, f)
                    if os.path.isfile(p):
                        yield Source(self.name, "tmp/%s/%s" % (proj, f), p)
            chats = os.path.join(pdir, "chats")
            for dirpath, dirnames, files in os.walk(chats):
                dirnames.sort()
                for f in sorted(files):
                    if f.endswith(".jsonl") or (f.startswith("session-") and f.endswith(".json")):
                        p = os.path.join(dirpath, f)
                        rel = os.path.relpath(p, tmp).replace(os.sep, "/")
                        yield Source(self.name, "tmp/" + rel, p)

    def records(self, src: Source) -> Iterator[dict]:
        if not src.path.endswith(".json"):
            yield from super().records(src)
            return
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
        except ValueError:
            yield from super().records(src)
            return
        name = os.path.basename(src.path)
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            head = {k: v for k, v in data.items() if k != "messages"}
            yield head
            for m in data["messages"]:
                yield m if isinstance(m, dict) else {"_value": m}
        elif name.startswith("checkpoint-") and isinstance(data, dict) and isinstance(data.get("history"), list):
            yield {k: v for k, v in data.items() if k != "history"}
            for m in data["history"]:
                yield m if isinstance(m, dict) else {"_value": m}
        elif isinstance(data, list):
            for m in data:
                yield m if isinstance(m, dict) else {"_value": m}
        else:
            yield data if isinstance(data, dict) else {"_value": data}

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if "sessionId" in rec and "messageId" in rec and "message" in rec:  # logs.json entry
            yield from _keyed(rec, {"message": "human" if rec.get("type") == "user" else "other"})
        else:
            yield from _message(rec)


READER = GeminiCliReader
