"""Qwen Code (npm @qwen-code/qwen-code, binary `qwen`), a Gemini CLI fork.

Store, verified against the QwenLM/qwen-code source on main (core 0.29.10, 2026-12):
packages/core/src/config/storage.ts, utils/paths.ts, services/chatRecordingService.ts,
services/sessionService.ts, agents/agent-transcript.ts, core/logger.ts; older layout from the
v0.0.14-v0.3.0 tags of chatRecordingService.ts.

Base dirs: config home `~/.qwen` (`os.homedir()`: `$HOME` on Linux/macOS, `%USERPROFILE%` on
Windows), overridden by `QWEN_HOME`. Runtime data (sessions, tmp) lives under the runtime dir:
`QWEN_RUNTIME_DIR`, else settings `advanced.runtimeOutputDir`, else the config home.
The env vars are honoured only when `self.home` is the real user's home (so a test fixture never
reads the machine's store); an absolute or `~` `runtimeOutputDir` in `<config home>/settings.json`
is honoured always. A relative `runtimeOutputDir` is resolved per project and cannot be found.

- v0.5+: `<runtime>/projects/<sanitized cwd>/chats/<sessionId>.jsonl` (sanitized = every
  non-alphanumeric char of the project path turned into `-`, lowercased on Windows), archived
  sessions in `chats/archive/`, sidecars `<id>.title.json`, `.runtime.json`, `.worktree.json`,
  `.pr.json`, `.ledger.jsonl` next to them. Background subagents:
  `projects/<p>/subagents/<sessionId>/agent-<id>.jsonl` (+ `.meta.json`).
  JSONL lines are ChatRecords `{uuid, parentUuid, sessionId, timestamp, type: user|assistant|
  tool_result|system, subtype?, provenance?, cwd, version, message?: Content{role, parts},
  toolCallResult?: {callId, responseParts, resultDisplay, error, ...}, systemPayload?, model, ...}`.
  systemPayload by subtype: user prompt `{displayText, hookContext, ...}`, slash_command
  `{rawCommand, outputHistoryItems}`, at_command `{filesRead, message, userText}`,
  mid_turn_user_message `{displayText}`, chat_compression `{info, compressedHistory: Content[]}`.
- v0.0.x-v0.3: Gemini CLI layout under `<runtime>/tmp/<sha256 of project path>/`:
  `chats/session-*.json`, `logs.json`, `checkpoint-*.json` (read with GeminiCliReader's
  record and text logic). `logs.json` and `checkpoint-*.json` are still written there today.

Qwen Code is not used on the machine this was written on, so no real files were checked.
"""
import json
import os
from typing import Iterator, List, Tuple

from .base import Source
from ._shared import walk
from .gemini import GeminiCliReader, _keyed, _parts

# Records of type "user" that are not the person typing.
_NOT_HUMAN_PROVENANCE = {"assistant_output", "tool_result", "execution_output", "goal_control",
                         "goal_runtime", "system", "external_agent", "mod_prompt"}
_NOT_HUMAN_SUBTYPE = {"notification", "background_task_completed", "background_notification_delivery",
                      "cron", "agent_mention", "agent_message", "agent_bootstrap", "agent_launch_prompt"}
_ROLE = {"user": "human", "model": "assistant", "assistant": "assistant"}


def _content_list(v) -> Iterator[Tuple[str, str]]:
    """A Content[] (e.g. a compressed history): parts tagged by each entry's role."""
    if not isinstance(v, list):
        yield from walk(v, "other")
        return
    for c in v:
        if not isinstance(c, dict):
            yield from walk(c, "other")
            continue
        kind = _ROLE.get(c.get("role"), "other")
        for k, x in c.items():
            yield "other", k
            yield from (_parts(x, kind) if k == "parts" else walk(x, "other"))


def _record(rec: dict) -> Iterator[Tuple[str, str]]:
    t = rec.get("type")
    sub = rec.get("subtype")
    human = (t == "user" and rec.get("provenance") not in _NOT_HUMAN_PROVENANCE
             and sub not in _NOT_HUMAN_SUBTYPE)
    if t == "user":
        msg_kind = "human" if human else "other"
    elif t == "assistant":
        msg_kind = "assistant"
    elif t == "tool_result":
        msg_kind = "tool_result"
    else:
        msg_kind = "other"
    pay_human = human or sub in ("slash_command", "at_command", "mid_turn_user_message")
    for k, v in rec.items():
        yield "other", k
        if k == "message" and isinstance(v, dict):
            for mk, mv in v.items():
                yield "other", mk
                yield from (_parts(mv, msg_kind) if mk == "parts" else walk(mv, "other"))
        elif k == "message":
            yield from walk(v, msg_kind)
        elif k == "toolCallResult":
            yield from walk(v, "tool_result")
        elif k == "systemPayload" and isinstance(v, dict):
            hk = "human" if pay_human else "other"
            for pk, pv in v.items():
                yield "other", pk
                if pk in ("displayText", "userText", "rawCommand"):
                    yield from walk(pv, hk)
                elif pk == "compressedHistory":
                    yield from _content_list(pv)
                else:
                    yield from walk(pv, "other")
        else:
            yield from walk(v, "other")


class QwenCodeReader(GeminiCliReader):
    name = "qwen-code"

    def _real_home(self) -> bool:
        return os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~"))

    def _expand(self, p: str) -> str:
        if p == "~" or p.startswith("~/") or p.startswith("~\\"):
            p = os.path.join(self.home, p[2:])
        return p

    def _bases(self) -> List[Tuple[str, str]]:
        """(label, dir) runtime base dirs to scan; label prefixes the export path."""
        config = os.path.join(self.home, ".qwen")
        real = self._real_home()
        env_home = os.environ.get("QWEN_HOME") if real else None
        if env_home:
            config = self._expand(env_home)
        out = [("", config)]
        try:
            with open(os.path.join(config, "settings.json"), encoding="utf-8") as fh:
                rod = ((json.load(fh) or {}).get("advanced") or {}).get("runtimeOutputDir")
        except (OSError, ValueError, AttributeError):
            rod = None
        if isinstance(rod, str) and rod:
            rod = self._expand(rod)
            if os.path.isabs(rod):
                out.append(("runtimeOutputDir", rod))
        env_rt = os.environ.get("QWEN_RUNTIME_DIR") if real else None
        if env_rt:
            env_rt = self._expand(env_rt)
            if os.path.isabs(env_rt):
                out.append(("QWEN_RUNTIME_DIR", env_rt))
        seen, uniq = set(), []
        for label, d in out:
            key = os.path.realpath(d)
            if key not in seen:
                seen.add(key)
                uniq.append((label, d))
        return uniq

    def sources(self) -> Iterator[Source]:
        for label, base in self._bases():
            pre = label + "/" if label else ""
            yield from self._projects(base, pre)
            yield from self._tmp(base, pre)

    def _projects(self, base, pre) -> Iterator[Source]:
        root = os.path.join(base, "projects")
        try:
            projects = sorted(os.listdir(root))
        except OSError:
            return
        for proj in projects:
            for sub in ("chats", "subagents"):
                for dirpath, dirnames, files in os.walk(os.path.join(root, proj, sub)):
                    dirnames.sort()
                    for f in sorted(files):
                        if f.endswith(".jsonl") or f.endswith(".json"):
                            p = os.path.join(dirpath, f)
                            rel = os.path.relpath(p, base).replace(os.sep, "/")
                            yield Source(self.name, pre + rel, p)

    def _tmp(self, base, pre) -> Iterator[Source]:
        tmp = os.path.join(base, "tmp")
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
                        yield Source(self.name, "%stmp/%s/%s" % (pre, proj, f), p)
            for dirpath, dirnames, files in os.walk(os.path.join(pdir, "chats")):
                dirnames.sort()
                for f in sorted(files):
                    if f.endswith(".jsonl") or (f.startswith("session-") and f.endswith(".json")):
                        p = os.path.join(dirpath, f)
                        rel = os.path.relpath(p, tmp).replace(os.sep, "/")
                        yield Source(self.name, pre + "tmp/" + rel, p)

    def records(self, src: Source) -> Iterator[dict]:
        if "/projects/" in "/" + src.rel and src.path.endswith(".json"):
            # Sidecar (title, runtime, worktree, subagent meta): one record.
            try:
                with open(src.path, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
            except ValueError:
                yield from super(GeminiCliReader, self).records(src)
                return
            yield data if isinstance(data, dict) else {"_value": data}
            return
        yield from super().records(src)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if "uuid" in rec and rec.get("type") in ("user", "assistant", "tool_result", "system"):
            yield from _record(rec)
        elif "sessionId" in rec and "messageId" in rec and "message" in rec:  # logs.json entry
            yield from _keyed(rec, {"message": "human" if rec.get("type") == "user" else "other"})
        else:
            yield from super().texts(rec)


READER = QwenCodeReader
