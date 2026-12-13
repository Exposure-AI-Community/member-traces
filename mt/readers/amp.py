"""Amp (Sourcegraph's `amp` CLI; npm @sourcegraph/amp, renamed @ampcode/cli).

Where the history is, verified against the shipped bundles:
- Today threads live on ampcode.com only (thread actors on the server). @ampcode/cli-linux-x64
  0.0.1797134443-g419ea7 (Dec 2026, a Bun binary) has no local thread store: `amp threads export`
  and `amp threads raw` fetch from the server, and its own help text says "The full thread is
  stored server-side". Such threads cannot be read from disk.
- JS builds up to 0.0.1774959077-ga71644 (2026-03-31; checked in dist/main.js of 0.0.1758672103-g67951c,
  0.0.1771315770-g75b756 and by bisection; gone from 0.0.1774963753-g9f23e6 on, which has no
  code that deletes the old files) kept every thread as one pretty-printed JSON file:
  `<data>/amp/threads/<T-uuid>.json` (written via `<file>.amptmp` + rename), where `<data>` =
  `$XDG_DATA_HOME` or `~/.local/share` on Linux, macOS and Windows alike (no platform branch;
  Windows: `%USERPROFILE%\\.local\\share\\amp`). Dev builds used `threads-development/` (not read).
- Prompt history (dist/main.js 0.0.1778668266-ga89ba0; the string `history.jsonl` and the
  "Migrating from old history.json" message are still in the current binary): `<data>/amp/history.jsonl`,
  one `{"text": <prompt>, "cwd": <dir>}` per line (or a bare string); the older `history.json` is a
  JSON array of prompt strings. The current binary's data dir is `$XDG_DATA_HOME/amp` or
  `~/.local/share/amp` on Linux, but always `~/.local/share/amp` on macOS and Windows.
Not read: `~/.cache/amp/logs/` (debug logs), `secrets.json`, `~/.amp/file-changes/` (undo backups of
edited files), `thread-imports.json`.

Thread JSON (0.0.1771315770): `{v, id, created, title?, agentMode?, env:{initial:{trees, platform, tags}},
messages:[...], draft?, queuedMessages?:[{id, queuedMessage:<user message>}], relationships?, meta?, ...}`.
A thread file becomes one header record (the thread without `messages`) plus one record per message:
- `{role:"user", messageId, content:[text{text} | image{source} | tool_result{toolUseID, run:{status,
  result | error, ...}}], fileMentions?, userState?, interrupted?, discoveredGuidanceFiles?}`
- `{role:"assistant", messageId, content:[text{text} | thinking{thinking, signature} |
  redacted_thinking{data} | tool_use{id, name, input, inputPartialJSON?, normalizedInput?} |
  server_tool_use{...}], state:{type, stopReason}, usage}`
- `{role:"info", content:[summary{summary:{type, summary}} | manual_bash_invocation{args, toolRun, hidden}
  | text{text}]}`; `args` is the shell command the person typed, `toolRun` its output.
"""
import json
import os
from typing import Iterator, List, Tuple

from ._shared import walk
from .base import Reader, Source

ROLES = {"user", "assistant", "info"}


def _content_item(b, role) -> Iterator[Tuple[str, str]]:
    if not isinstance(b, dict):
        yield from walk(b, "human" if role == "user" else "assistant" if role == "assistant" else "other")
        return
    t = b.get("type")
    text_kind = {"user": "human", "assistant": "assistant"}.get(role, "other")
    fields = {
        "text": {"text": text_kind},
        "thinking": {"thinking": "thinking"},
        "tool_use": {"input": "tool_input", "inputPartialJSON": "tool_input",
                     "inputIncomplete": "tool_input", "normalizedInput": "tool_input"},
        "server_tool_use": {"input": "tool_input"},
        "tool_result": {"run": "tool_result", "content": "tool_result"},
        "manual_bash_invocation": {"args": "human", "toolRun": "tool_result"},
    }.get(t, {})
    for k, v in b.items():
        yield "other", k
        if t == "summary" and k == "summary":
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    yield "other", k2
                    yield from walk(v2, "assistant" if k2 == "summary" else "other")
            else:
                yield from walk(v, "assistant")
        else:
            yield from walk(v, fields.get(k, "other"))


def _message(m, role=None) -> Iterator[Tuple[str, str]]:
    if not isinstance(m, dict):
        yield from walk(m, "other")
        return
    role = m.get("role", role)
    for k, v in m.items():
        yield "other", k
        if k == "content":
            if isinstance(v, list):
                for b in v:
                    yield from _content_item(b, role)
            else:
                yield from walk(v, {"user": "human", "assistant": "assistant"}.get(role, "other"))
        elif k == "fileMentions":
            yield from walk(v, "tool_result")   # contents of the files the person @-mentioned
        else:
            yield from walk(v, "other")


class AmpReader(Reader):
    name = "amp"

    def data_dirs(self) -> List[str]:
        dirs = [os.path.join(self.home, ".local", "share", "amp")]
        xdg = os.environ.get("XDG_DATA_HOME")
        # Honour XDG only for the real user's home, so a fixture home never reads the machine's store.
        if xdg and os.path.isabs(xdg) and os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~")):
            dirs.insert(0, os.path.join(xdg, "amp"))
        out, seen = [], set()
        for d in dirs:
            r = os.path.realpath(d)
            if r not in seen:
                seen.add(r)
                out.append(d)
        return out

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        for d in self.data_dirs():
            if not os.path.isdir(d):
                continue
            found = []
            tdir = os.path.join(d, "threads")
            if os.path.isdir(tdir):
                try:
                    names = sorted(os.listdir(tdir))
                except OSError:
                    names = []
                found += [os.path.join(tdir, f) for f in names if f.endswith(".json")]
            found += [os.path.join(d, f) for f in ("history.jsonl", "history.json")]
            for p in found:
                if not os.path.isfile(p):
                    continue
                ap = os.path.abspath(p)
                if ap.startswith(home + os.sep):
                    rel = os.path.relpath(ap, home)
                else:
                    rel = os.path.join("amp", os.path.relpath(ap, d))   # $XDG_DATA_HOME outside home
                yield Source(self.name, rel.replace(os.sep, "/"), p)

    def records(self, src: Source) -> Iterator[dict]:
        base = os.path.basename(src.path)
        if base == "history.jsonl":
            for rec in super().records(src):
                yield rec if isinstance(rec, dict) else {"text": rec}
            return
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError as e:
            yield {"_error": str(e)}
            return
        try:
            data = json.loads(raw)
        except ValueError:
            if raw.strip():
                yield {"_unparsed": raw}
            return
        if base == "history.json":
            for x in data if isinstance(data, list) else [data]:
                yield x if isinstance(x, dict) else {"text": x}
            return
        if not isinstance(data, dict):
            yield {"_unparsed": raw}
            return
        msgs = data.get("messages")
        if not isinstance(msgs, list):
            yield data
            return
        yield {k: v for k, v in data.items() if k != "messages"}
        for m in msgs:
            yield m if isinstance(m, dict) else {"_unparsed": json.dumps(m)}

    def structural(self, rec: dict) -> dict:
        rec = super().structural(rec)

        def scrub(v):
            if isinstance(v, list):
                return [scrub(x) for x in v]
            if isinstance(v, dict):
                if v.get("type") == "redacted_thinking" and isinstance(v.get("data"), str):
                    v = dict(v, data="")   # encrypted reasoning: unreadable
                return {k: scrub(x) for k, x in v.items()}
            return v
        return scrub(rec)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if rec.get("role") in ROLES and "content" in rec:
            yield from _message(rec)
            return
        if set(rec) <= {"text", "cwd"} and "text" in rec:   # prompt history line
            for k, v in rec.items():
                yield "other", k
                yield from walk(v, "human" if k == "text" else "other")
            return
        for k, v in rec.items():   # thread header
            yield "other", k
            if k == "queuedMessages" and isinstance(v, list):
                for q in v:
                    if isinstance(q, dict):
                        for k2, v2 in q.items():
                            yield "other", k2
                            if k2 == "queuedMessage" and isinstance(v2, dict):
                                yield from _message(v2, "user")
                            else:
                                yield from walk(v2, "other")
                    else:
                        yield from walk(q, "human")
            elif k == "draft":
                yield from walk(v, "human")
            else:
                yield from walk(v, "other")


READER = AmpReader
