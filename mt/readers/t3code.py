"""T3 Code (github.com/pingdotgg/t3code): a GUI that drives Codex, Claude Code, Cursor, OpenCode, Pi...

Verified from the source (main, 2026-12-09):
- apps/server/src/os-jank.ts `resolveBaseDir`: base dir is `~/.t3` (or $T3CODE_HOME).
- apps/server/src/config.ts `deriveServerPaths`: state dir `<base>/userdata` (`<base>/dev` for dev
  servers), database `<state>/statev2.sqlite`. Builds before 0.1.0 used `<state>/state.sqlite`
  (persistence/initializeV2Database.ts, Migrations/063_DropUnusedV1Projections.ts).
- Tables (persistence/Migrations/055_OrchestrationV2.ts, 005_Projections.ts): conversation
  projections whose `payload_json` holds the contract objects in
  packages/contracts/src/orchestrationV2.ts (`OrchestrationV2ConversationMessage`,
  `OrchestrationV2TurnItem`, plans, subagents, context handoffs).

T3 Code also lets each provider write its own native history (e.g. Codex's ~/.codex/sessions), which
that agent's reader exports; this reader exports T3's own copy of the threads.

Only conversation tables are read: never auth_*, secrets, pairing links, the raw event log
(`orchestration_v2_events` duplicates the projections) or checkpoint diff blobs.
One Source per (database, table): rel = `<userdata|dev>/<db file>/<table>.jsonl`.
"""
import json
import os
import shutil
import sqlite3
import tempfile
from typing import Iterator, Tuple

from .base import Reader, Source

STATE_DIRS = ("userdata", "dev")
DB_FILES = ("statev2.sqlite", "state.sqlite")

TABLES = (
    # V2 (statev2.sqlite)
    "orchestration_v2_projection_threads",
    "orchestration_v2_projection_messages",
    "orchestration_v2_projection_turn_items",
    "orchestration_v2_projection_plans",
    "orchestration_v2_projection_subagents",
    "orchestration_v2_projection_context_handoffs",
    # V1 (state.sqlite, pre-0.1.0)
    "projection_threads",
    "projection_thread_messages",
    "projection_thread_activities",
    "projection_thread_proposed_plans",
)

ROLE_KIND = {"user": "human", "assistant": "assistant"}

# OrchestrationV2TurnItem: payload key -> kind, per item `type`.
TURN_ITEM_FIELDS = {
    "user_message": {"text": "human"},
    "assistant_message": {"text": "assistant"},
    "reasoning": {"text": "thinking"},
    "proposed_plan": {"markdown": "assistant"},
    "todo_list": {"steps": "assistant", "explanation": "assistant"},
    "user_input_request": {"questions": "assistant", "questionAnswer": "human"},
    "file_change": {"diffStr": "tool_input", "oldStr": "tool_input", "newStr": "tool_input",
                    "changes": "tool_input"},
    "command_execution": {"input": "tool_input", "output": "tool_result"},
    "file_search": {"pattern": "tool_input", "results": "tool_result"},
    "web_search": {"patterns": "tool_input", "results": "tool_result"},
    "dynamic_tool": {"input": "tool_input", "output": "tool_result"},
    "approval_request": {"prompt": "tool_input", "reason": "tool_input"},
    "subagent": {"prompt": "tool_input", "progress": "tool_result", "result": "tool_result"},
    "compaction": {"summary": "assistant"},
    "handoff": {"summary": "assistant"},
}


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


def _walk_fields(d: dict, fields: dict) -> Iterator[Tuple[str, str]]:
    for k, x in d.items():
        yield "other", k
        yield from _walk(x, fields.get(k, "other"))


class T3CodeReader(Reader):
    name = "t3code"

    def base(self) -> str:
        return os.path.join(self.home, ".t3")

    def sources(self) -> Iterator[Source]:
        base = self.base()
        for sd in STATE_DIRS:
            for dbf in DB_FILES:
                path = os.path.join(base, sd, dbf)
                if not os.path.isfile(path):
                    continue
                try:
                    tables = self._tables(path)
                except Exception:
                    continue
                for t in TABLES:
                    if t in tables:
                        yield Source(self.name, "%s/%s/%s.jsonl" % (sd, dbf, t), path)

    # --- sqlite, always on a private copy, read-only ---------------------------------------------
    def _open_copy(self, path: str):
        tmp = tempfile.mkdtemp(prefix="mt-t3code-")
        dst = os.path.join(tmp, os.path.basename(path))
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                shutil.copy2(path + suffix, dst + suffix)
        con = sqlite3.connect("file:%s?mode=ro" % dst, uri=True)
        con.row_factory = sqlite3.Row
        return con, tmp

    def _tables(self, path: str) -> set:
        con, tmp = self._open_copy(path)
        try:
            return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def records(self, src: Source) -> Iterator[dict]:
        table = src.rel.rsplit("/", 1)[-1][: -len(".jsonl")]
        if table not in TABLES:
            return
        con, tmp = self._open_copy(src.path)
        try:
            for row in con.execute('SELECT * FROM "%s" ORDER BY rowid' % table):
                rec = {"table": table}
                for k in row.keys():
                    v = row[k]
                    if isinstance(v, bytes):
                        v = v.decode("utf-8", "replace")
                    if k.endswith("_json") and isinstance(v, str):
                        try:
                            v = json.loads(v)
                        except ValueError:
                            pass
                    rec[k] = v
                yield rec
        finally:
            con.close()
            shutil.rmtree(tmp, ignore_errors=True)

    # --- classification ----------------------------------------------------------------------------
    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        table = rec.get("table")
        payload = rec.get("payload_json")
        for k, v in rec.items():
            yield "other", k
            if k == "payload_json" and isinstance(payload, dict):
                yield from self._payload(table, rec, payload)
            elif (k == "text" and table == "projection_thread_messages") or (
                    k == "search_text" and table == "orchestration_v2_projection_messages"):
                yield from _walk(v, ROLE_KIND.get(rec.get("role"), "other"))
            elif k == "plan_markdown":
                yield from _walk(v, "assistant")
            elif k == "payload_json" and table == "projection_thread_activities":
                yield from _walk(v, "tool_result")
            else:
                yield from _walk(v, "other")

    def _payload(self, table, rec, p) -> Iterator[Tuple[str, str]]:
        if table == "orchestration_v2_projection_messages":
            role = p.get("role", rec.get("role"))
            return _walk_fields(p, {"text": ROLE_KIND.get(role, "other")})
        if table == "orchestration_v2_projection_turn_items":
            return _walk_fields(p, TURN_ITEM_FIELDS.get(p.get("type", rec.get("type")), {}))
        if table == "orchestration_v2_projection_plans":
            return _walk_fields(p, {"markdown": "assistant", "steps": "assistant",
                                    "explanation": "assistant"})
        if table == "orchestration_v2_projection_subagents":
            return _walk_fields(p, {"prompt": "tool_input", "progress": "tool_result",
                                    "result": "tool_result"})
        if table == "orchestration_v2_projection_context_handoffs":
            return _walk_fields(p, {"summaryText": "assistant"})
        if table == "projection_thread_activities":
            # V1 activity payloads (tool lifecycle) were not verified field by field.
            return _walk(p, "tool_result")
        return _walk(p, "other")


READER = T3CodeReader
