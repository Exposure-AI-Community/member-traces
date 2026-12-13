"""Hermes Agent (NousResearch/hermes-agent, binary `hermes`).

Store, verified against the source at commit 0cc22e86 (2026-12-13):
- hermes_constants.py: home is `~/.hermes` (Windows: `%LOCALAPPDATA%\\hermes`), each extra profile
  is `<home>/profiles/<name>` with the same layout.
- persistence/sqlite/_schema_ddl.py: `<home>/state.db` holds `sessions` (id, source, title, cwd,
  system_prompt, ...), `messages` (session_id, role, content, tool_calls, tool_name, reasoning,
  reasoning_content, reasoning_details, api_content, ...) and `system_prompts` (hash, prompt).
  Messages are OpenAI-shaped: role user / assistant / tool / system, `tool_calls` a JSON list of
  {function: {name, arguments}}.

Hermes is also a chat bot: sessions whose `source` is a messaging platform (gateway/config.py,
`Platform`) hold other people's messages and are not read. Only sessions started on this machine
(cli, tui, desktop, acp, local, subagent, ...) are.

Not read: `<home>/sessions/*.jsonl`, the rescue spool for messages the database could not take.
ponytail: add it if members turn out to have chats that exist only there.
"""
import os
from typing import Iterator, Tuple

from ._shared import sqlite_rows, walk
from .base import Reader, Source

MESSAGING = {"telegram", "discord", "whatsapp", "whatsapp_cloud", "slack", "signal", "mattermost", "matrix",
             "email", "sms", "webhook", "msgraph_webhook", "bluebubbles", "relay"}
_ROLE = {"user": "human", "assistant": "assistant", "tool": "tool_result"}
_THINK = {"reasoning", "reasoning_content", "reasoning_details", "codex_reasoning_items"}


class HermesReader(Reader):
    name = "hermes"

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        roots = [os.path.join(home, ".hermes"), os.path.join(home, "AppData", "Local", "hermes")]
        for root in roots:
            profiles = os.path.join(root, "profiles")
            names = sorted(os.listdir(profiles)) if os.path.isdir(profiles) else []
            for d in [root] + [os.path.join(profiles, n) for n in names]:
                p = os.path.join(d, "state.db")
                if os.path.isfile(p):
                    yield Source(self.name, os.path.relpath(p, home).replace(os.sep, "/"), p)

    def records(self, src: Source) -> Iterator[dict]:
        skip, held = set(), []
        # sessions come first (alphabetical order would put messages first), so their sources are known
        for t, row in sqlite_rows(src.path, ["sessions"]):
            if t == "sessions" and str(row.get("source") or "").lower() in MESSAGING:
                skip.add(row.get("id"))
            else:
                held.append({"table": t, "row": row})
        yield from held
        for t, row in sqlite_rows(src.path, ["messages", "system_prompts"]):
            if t == "messages" and row.get("session_id") in skip:
                continue
            yield {"table": t, "row": row}

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        row = rec.get("row")
        if rec.get("table") != "messages" or not isinstance(row, dict):
            yield from walk(rec)
            return
        yield "other", "table"
        yield "other", "messages"
        yield "other", "row"
        text = _ROLE.get(row.get("role"), "other")
        for k, v in row.items():
            yield "other", k
            if k in ("content", "api_content"):
                yield from walk(v, text)
            elif k in _THINK:
                yield from walk(v, "thinking")
            elif k == "tool_calls":
                yield from walk(v, "tool_input")
            else:
                yield from walk(v)


READER = HermesReader
