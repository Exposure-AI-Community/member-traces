"""Crush (charmbracelet/crush, binary `crush`).

Store, verified against the crush source (tags v0.1.0 and v1.0.0, main of 2026-12):
- One SQLite database per project: `<data dir>/crush.db` (WAL), where the data dir is the closest
  `.crush` folder at or above the working directory, else `<cwd>/.crush`, unless `data_directory`
  (or `--data-dir`) points elsewhere (internal/config/load.go, internal/db/connect.go).
- Global data dir (internal/config/load.go GlobalConfigData): `$CRUSH_GLOBAL_DATA`, else
  `$XDG_DATA_HOME/crush`, else `~/.local/share/crush` (Linux, macOS) or `%LOCALAPPDATA%\\crush`
  (Windows). It holds `crush.json` (config, may carry API keys: never read) and, since the project
  list was added (absent in v0.1.0), `projects.json` = `{"projects": [{path, data_dir,
  last_accessed}]}` (internal/projects/projects.go). `crush server` runs with the global dir as its
  workspace, so its sessions land in `<global>/.crush/crush.db`.
So the databases are found three ways, deduplicated: every `data_dir` in projects.json, the global
dir's own `.crush`, and a bounded walk of the home directory for `.crush/crush.db` (depth 6, other
dot-dirs, node_modules and the like skipped) for projects used before projects.json existed.

Tables (internal/db/migrations, sqlc models.go): `sessions(id, title, todos JSON [{content, status,
active_form}], ...)`, `messages(id, session_id, role user|assistant|tool|system, parts JSON, model,
...)`, `files(path, content)` (file snapshots the tools wrote), `read_files`, `compaction_ledger(kind,
text, sources, retires)` (distilled session memory), skill/MCP toggles, `goose_db_version`.
`parts` is a list of `{type, data}` (internal/message/message.go): text{text, hidden, context},
reasoning{thinking, signature, thought_signature, responses_data}, tool_call{id, name, input},
tool_result{tool_call_id, name, content, data, mime_type, metadata, is_error}, shell_command{command,
output, exit_code} (the person's `!` commands), sub_agent_report{label, output}, image_url{url},
binary{Path, MIMEType, Data base64}, finish{reason, message, details}.
Hidden user text (generated continuations) and `context` (host context, auto notes) are "other".
Every row becomes `{"table": <name>, "row": {column: value}}`.
"""
import json
import os
from typing import Iterator, List, Optional, Tuple

from .base import Reader, Source, blob_note, strip_blobs
from ._shared import sqlite_rows, walk

MAX_DEPTH = 6
SKIP_DIRS = {"node_modules", "Library", "AppData", "__pycache__", "venv", "site-packages", "vendor",
             "target", "dist", "build", "snap"}
OPAQUE = {"thought_signature", "signature", "encrypted_content"}
_PART_FIELDS = {
    "reasoning": {"thinking": "thinking"},
    "tool_call": {"input": "tool_input"},
    "tool_result": {"content": "tool_result", "data": "tool_result", "metadata": "tool_result"},
    "shell_command": {"command": "human", "output": "tool_result"},
    "sub_agent_report": {"output": "tool_result"},
}


def _part(p, role: Optional[str]) -> Iterator[Tuple[str, str]]:
    if not isinstance(p, dict):
        yield from walk(p, "other")
        return
    t = p.get("type")
    data = p.get("data")
    if t == "text" and isinstance(data, dict):
        main = "other" if data.get("hidden") else {"user": "human", "assistant": "assistant"}.get(role, "other")
        fields = {"text": main}
    else:
        fields = _PART_FIELDS.get(t, {})
    for k, v in p.items():
        yield "other", k
        if k == "data" and isinstance(v, dict):
            for dk, dv in v.items():
                yield "other", dk
                yield from walk(dv, fields.get(dk, "other"))
        else:
            yield from walk(v, "other")


def _todos(v) -> Iterator[Tuple[str, str]]:
    if not isinstance(v, list):
        yield from walk(v, "other")
        return
    for t in v:
        if isinstance(t, dict):
            for k, x in t.items():
                yield "other", k
                yield from walk(x, "assistant" if k in ("content", "active_form") else "other")
        else:
            yield from walk(t, "assistant")


def _structural(v, key=None):
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k in OPAQUE and isinstance(x, str):
                out[k] = ""
            elif k == "Data" and isinstance(x, str) and len(x) >= 64:   # binary part, base64
                out[k] = blob_note(x)
            else:
                out[k] = _structural(x, k)
        return out
    if isinstance(v, list):
        return [_structural(x, key) for x in v]
    return v


class CrushReader(Reader):
    name = "crush"

    # -- where ---------------------------------------------------------------------------------
    def _real_home(self) -> bool:
        return os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~"))

    def global_dirs(self) -> List[str]:
        out = []
        if self._real_home():   # env overrides only for the real user, so a fixture never reads this machine
            for var, sub in (("CRUSH_GLOBAL_DATA", ""), ("XDG_DATA_HOME", "crush"), ("LOCALAPPDATA", "crush")):
                v = os.environ.get(var)
                if v and os.path.isabs(v):
                    out.append(os.path.join(v, sub) if sub else v)
        out.append(os.path.join(self.home, ".local", "share", "crush"))
        out.append(os.path.join(self.home, "AppData", "Local", "crush"))
        return out

    def _from_projects(self) -> Iterator[str]:
        for g in self.global_dirs():
            yield os.path.join(g, ".crush", "crush.db")
            yield os.path.join(g, "crush.db")
            try:
                with open(os.path.join(g, "projects.json"), encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            projects = data.get("projects") if isinstance(data, dict) else None
            for p in projects if isinstance(projects, list) else []:
                if not isinstance(p, dict):
                    continue
                d = p.get("data_dir")
                if isinstance(d, str) and d:
                    if not os.path.isabs(d) and isinstance(p.get("path"), str):
                        d = os.path.join(p["path"], d)
                    yield os.path.join(d, "crush.db")

    def _from_walk(self) -> Iterator[str]:
        home = os.path.abspath(self.home)
        base_depth = home.rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, _ in os.walk(home, onerror=lambda e: None):
            depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
            if ".crush" in dirnames:
                yield os.path.join(dirpath, ".crush", "crush.db")
            if depth >= MAX_DEPTH:
                dirnames[:] = []
                continue
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
                                 and not os.path.islink(os.path.join(dirpath, d)))

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        seen = set()
        for p in list(self._from_projects()) + list(self._from_walk()):
            if not os.path.isfile(p):
                continue
            real = os.path.realpath(p)
            if real in seen:
                continue
            seen.add(real)
            ap = os.path.abspath(p)
            rel = os.path.relpath(ap, home)
            if rel.startswith(".."):
                drive, rest = os.path.splitdrive(ap)
                rel = os.path.join("_outside_home", drive.replace(":", ""), rest.lstrip("\\/"))
            yield Source(self.name, rel.replace(os.sep, "/"), p)

    # -- what ----------------------------------------------------------------------------------
    def records(self, src: Source) -> Iterator[dict]:
        for table, row in sqlite_rows(src.path):
            yield {"table": table, "row": row}

    def structural(self, rec: dict) -> dict:
        return strip_blobs(_structural(rec))

    # -- kinds ---------------------------------------------------------------------------------
    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t, row = rec.get("table"), rec.get("row")
        if not (isinstance(t, str) and isinstance(row, dict) and set(rec) <= {"table", "row"}):
            yield from walk(rec, "other")
            return
        yield "other", "table"
        yield "other", t
        yield "other", "row"
        for k, v in row.items():
            yield "other", k
            if t == "messages" and k == "parts" and isinstance(v, list):
                for p in v:
                    yield from _part(p, row.get("role"))
            elif t == "sessions" and k == "todos":
                yield from _todos(v)
            elif t == "files" and k == "content":
                yield from walk(v, "tool_result")
            elif t == "compaction_ledger" and k == "text":
                yield from walk(v, "assistant")
            else:
                yield from walk(v, "other")


READER = CrushReader
