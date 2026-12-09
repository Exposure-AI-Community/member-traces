"""Cline, Roo Code and (legacy) Kilo Code: VS Code extensions that share one task layout.

Verified against the sources (Dec 2026):
- cline/cline apps/vscode/src/core/storage/disk.ts: GlobalFileNames, task dir =
  `<globalStorage>/tasks/<taskId>/` with api_conversation_history.json, ui_messages.json,
  context_history.json, task_metadata.json (also settings.json: skipped).
  apps/vscode/src/sdk/legacy-state-reader.ts: same `tasks/<id>/` layout under `~/.cline/data`
  (CLI / standalone). sdk/packages/core/src/services/session-artifacts.ts + session-data.ts:
  the new SDK keeps `~/.cline/data/sessions/<id>/<id>.messages.json` ({version, sessionId, ...,
  messages: [Message]}, Message = Anthropic-like blocks, sdk/packages/shared/src/llms/messages.ts),
  `<id>.json` (manifest) and `<id>.compaction.json`.
  apps/vscode/src/shared/ExtensionMessage.ts: ClineMessage {ts, type ask|say, ask, say, text, reasoning, images, ...}.
- RooCodeInc/Roo-Code src/shared/globalFileNames.ts: same file names plus history_item.json;
  src/core/task-persistence/apiMessages.ts: ApiMessage = MessageParam + reasoning extras;
  packages/types/src/message.ts: clineMessageSchema / clineAsks / clineSays.
- Kilo-Org/kilocode packages/kilo-vscode/src/legacy-migration/sessions/migrate.ts: the old
  Kilo Code extension (`kilocode.kilo-code`) kept the Roo layout in `<globalStorage>/tasks`.
"""
import json
import os
import re
from typing import Iterator, List, Optional, Tuple

from .base import Reader, Source

APPS = ("Code", "Code - Insiders", "Code - OSS", "Cursor", "VSCodium", "Windsurf")
REMOTE = (".vscode-server", ".vscode-server-insiders", ".vscodium-server", ".cursor-server", ".windsurf-server")
TASK_FILES = ("api_conversation_history.json", "ui_messages.json", "context_history.json",
              "task_metadata.json", "history_item.json")

# Keys whose string values are identifiers / structure, never prose.
META_KEYS = {"type", "role", "id", "tool_use_id", "call_id", "name", "media_type", "mediaType",
             "ts", "say", "ask", "signature", "cache_control"}
THINK_KEYS = {"thinking", "reasoning", "reasoning_content", "reasoning_details"}
THINK_TYPES = {"thinking", "redacted_thinking", "reasoning", "reasoning.text", "reasoning.summary"}

_TOOL_TEXT = re.compile(r"\s*(<environment_details>|\[[^\]\n]{1,200}\] Result:|<file_content|<files>|<explicit_instructions)")
_USER_TAGS = re.compile(r"<(task|feedback|answer|user_message|user_edit)>")

ASK_KIND = {
    "followup": "assistant", "plan_mode_respond": "assistant", "act_mode_respond": "assistant",
    "completion_result": "assistant",
    "command": "tool_input", "tool": "tool_input", "use_mcp_server": "tool_input",
    "browser_action_launch": "tool_input", "new_task": "tool_input", "use_subagents": "tool_input",
    "command_output": "tool_result", "api_req_failed": "tool_result",
}
SAY_KIND = {
    "task": "human", "user_feedback": "human", "user_feedback_diff": "human", "user_edit_todos": "human",
    "text": "assistant", "completion_result": "assistant", "plan_completion_result": "assistant",
    "subtask_result": "assistant",
    "reasoning": "thinking",
    "tool": "tool_input", "command": "tool_input", "browser_action": "tool_input",
    "browser_action_launch": "tool_input", "use_mcp_server": "tool_input",
    "mcp_server_request_started": "tool_input", "use_subagents": "tool_input", "subagent": "tool_input",
    "command_output": "tool_result", "browser_action_result": "tool_result",
    "mcp_server_response": "tool_result", "codebase_search_result": "tool_result",
    "hook_output_stream": "tool_result", "diff_error": "tool_result",
    "api_req_started": "tool_result", "api_req_finished": "tool_result", "api_req_retried": "tool_result",
    "condense_context": "tool_result",
}


def _ls(path: str) -> List[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def _walk(v, kind: str, key: Optional[str] = None) -> Iterator[Tuple[str, str]]:
    """Every leaf of `v` (dict keys included, like base.leaves), strings tagged with `kind`."""
    if isinstance(v, str):
        yield ("other" if key in META_KEYS else kind), v
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, kind, key)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield "other", k
            yield from _walk(x, kind, k)


def _user_text_kind(s: str) -> str:
    if _TOOL_TEXT.match(s) and not _USER_TAGS.search(s):
        return "tool_result"
    return "human"


def _block(b, role: str) -> Iterator[Tuple[str, str]]:
    """One content block of an Anthropic-style message."""
    if isinstance(b, str):
        yield (_user_text_kind(b) if role == "user" else "assistant"), b
        return
    if not isinstance(b, dict):
        yield from _walk(b, "other")
        return
    t = b.get("type")
    for k, x in b.items():
        yield "other", k
        if k in THINK_KEYS or t in THINK_TYPES and k not in META_KEYS:
            yield from _walk(x, "thinking", k)
        elif t == "tool_use" and k == "input":
            yield from _walk(x, "tool_input", k)
        elif t == "tool_result" and k == "content":
            if isinstance(x, list):
                for y in x:
                    if isinstance(y, dict) and isinstance(y.get("text"), str) and _USER_TAGS.search(y["text"]):
                        yield from _walk(y, "human")
                    else:
                        yield from _walk(y, "tool_result")
            elif isinstance(x, str) and _USER_TAGS.search(x):
                yield "human", x
            else:
                yield from _walk(x, "tool_result", k)
        elif t in ("text", None) and k == "text" and isinstance(x, str):
            yield (_user_text_kind(x) if role == "user" else "assistant"), x
        elif t == "file" and k == "content":
            yield from _walk(x, "tool_result", k)
        else:
            yield from _walk(x, "other", k)


def _api_message(rec: dict) -> Iterator[Tuple[str, str]]:
    role = rec.get("role")
    for k, x in rec.items():
        yield "other", k
        if k == "content":
            if isinstance(x, list):
                for b in x:
                    yield from _block(b, role)
            else:
                yield from _block(x, role)
        elif k in THINK_KEYS or (rec.get("type") == "reasoning" and k in ("summary", "text")):
            yield from _walk(x, "thinking", k)
        else:
            yield from _walk(x, "other", k)


def _ui_message(rec: dict) -> Iterator[Tuple[str, str]]:
    if rec.get("type") == "ask":
        kind = ASK_KIND.get(rec.get("ask"), "other")
    else:
        kind = SAY_KIND.get(rec.get("say"), "other")
    for k, x in rec.items():
        yield "other", k
        if k == "text":
            yield from _walk(x, kind, k)
        elif k in THINK_KEYS:
            yield from _walk(x, "thinking", k)
        else:
            yield from _walk(x, "other", k)


class _TaskReader(Reader):
    name = "cline-base"
    ext_ids = ()            # VS Code extension ids (lower-case globalStorage dir names)
    cline_home = False      # also read ~/.cline/data

    def _hosts(self) -> List[Tuple[str, str]]:
        """(slug, globalStorage dir) for every editor install that exists."""
        h = self.home
        cands = []
        for base, tag in ((os.path.join(h, ".config"), ""),
                          (os.path.join(h, "Library", "Application Support"), "mac-"),
                          (os.path.join(h, "AppData", "Roaming"), "win-")):
            for app in APPS:
                cands.append((tag + _slug(app), os.path.join(base, app, "User", "globalStorage")))
        for r in REMOTE:
            cands.append((_slug(r), os.path.join(h, r, "data", "User", "globalStorage")))
        out, seen = [], set()
        for slug, d in cands:
            if os.path.isdir(d) and slug not in seen:
                seen.add(slug)
                out.append((slug, d))
        return out

    def _tasks(self, slug: str, root: str) -> Iterator[Source]:
        tasks = os.path.join(root, "tasks")
        for tid in _ls(tasks):
            tdir = os.path.join(tasks, tid)
            if not os.path.isdir(tdir):
                continue
            for f in TASK_FILES:
                p = os.path.join(tdir, f)
                if os.path.isfile(p):
                    yield Source(self.name, "%s/tasks/%s/%s" % (slug, tid, f), p)

    def sources(self) -> Iterator[Source]:
        try:
            for slug, gs in self._hosts():
                for ext in self.ext_ids:
                    root = os.path.join(gs, ext)
                    if os.path.isdir(root):
                        yield from self._tasks(slug, root)
            if self.cline_home:
                data = os.path.join(self.home, ".cline", "data")
                if os.path.isdir(data):
                    yield from self._tasks("cline-data", data)
                    sess = os.path.join(data, "sessions")
                    for sid in _ls(sess):
                        sdir = os.path.join(sess, sid)
                        if not os.path.isdir(sdir):
                            continue
                        for f in _ls(sdir):
                            p = os.path.join(sdir, f)
                            if f.endswith(".json") and os.path.isfile(p):
                                yield Source(self.name, "cline-data/sessions/%s/%s" % (sid, f), p)
        except OSError:
            return

    def records(self, src: Source) -> Iterator[dict]:
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError:
            return
        try:
            data = json.loads(raw)
        except ValueError:
            if raw.strip():
                yield {"_unparsed": raw}
            return
        if isinstance(data, list):
            for x in data:
                yield x if isinstance(x, dict) else {"_value": x}
        elif isinstance(data, dict) and isinstance(data.get("messages"), list):
            # SDK session file: header first, then one record per message.
            head = {k: v for k, v in data.items() if k != "messages"}
            if head:
                yield head
            for x in data["messages"]:
                yield x if isinstance(x, dict) else {"_value": x}
        elif isinstance(data, dict):
            yield data
        else:
            yield {"_value": data}

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if not isinstance(rec, dict):
            yield from _walk(rec, "other")
        elif "role" in rec and "content" in rec or rec.get("type") == "reasoning" and "role" not in rec and "ts" not in rec:
            yield from _api_message(rec)
        elif rec.get("type") in ("ask", "say"):
            yield from _ui_message(rec)
        elif isinstance(rec.get("task"), str) and "id" in rec:
            # history_item.json / taskHistory entry: `task` is the user's first prompt.
            for k, x in rec.items():
                yield "other", k
                yield from _walk(x, "human" if k == "task" else "other", k)
        else:
            yield from _walk(rec, "other")


class ClineReader(_TaskReader):
    name = "cline"
    ext_ids = ("saoudrizwan.claude-dev",)
    cline_home = True


class RooReader(_TaskReader):
    name = "roo-code"
    ext_ids = ("rooveterinaryinc.roo-cline",)


class KiloLegacyReader(_TaskReader):
    """Kilo Code before its opencode rewrite (the rewrite stores elsewhere)."""
    name = "kilo-code-legacy"
    ext_ids = ("kilocode.kilo-code",)


READERS = [ClineReader, RooReader, KiloLegacyReader]
