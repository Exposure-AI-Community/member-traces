"""Google Antigravity: the `agy` CLI and the desktop app.

Roots (same layout in each): `~/.gemini/antigravity-cli/` (CLI, verified on real data),
`~/.gemini/antigravity/` (desktop app 2.x) and `~/.gemini/antigravity-ide/` (the IDE build); the
last two are from user reports on discuss.ai.google.dev and were not seen on a real machine.

What is exported, per root (Source.rel keeps the root's name as prefix):
- `conversations/<id>.db`: SQLite, one database per conversation (tables `trajectory_meta`,
  `steps`, `gen_metadata`, `executor_metadata`, `parent_references`, `trajectory_metadata_blob`,
  `battle_mode_infos`). Every row is a record `{"table", "row"}`. BLOB columns are serialized
  protobuf with no published schema: they are decoded from the wire format alone
  (`_shared.decode_proto`) into dicts keyed by field number; every UTF-8 string is recovered,
  numbers stay ints (sint/float/double cannot be told apart), and binary payloads that are not
  messages (JPEG screenshots, mostly) become `{"_bytes": n}`, i.e. they are dropped.
  Text kinds inside `steps.step_payload` come from field paths matched against the readable
  transcripts on real data: step_type 14 (user input) field 19 -> human; 15 (planner
  response) field 20 -> assistant, 20.3 -> thinking, 20.7 -> tool_input; 132 (tool step)
  field 140 -> tool_result; everything else "other". Field names are not known.
- `conversations/<id>.pb` (desktop app): protobuf, decoded the same way when it parses. Users
  report these are encrypted; a file that does not parse is skipped (nothing recoverable).
- `conversation_summaries.db`: tables `conversation_summaries`, `conversation_parents` and
  `conversations_fts_content` (the full-text index's stored text). The FTS index tables are
  not exported (binary token lists).
- `jetbox_summaries_proto.pb` and other top-level `*.pb`: decoded protobuf, one record.
- `annotations/<id>.pbtxt`: protobuf text format (conversation titles), parsed to a dict.
- `implicit/<id>.pb`: about 240 bytes each of high-entropy data, not protobuf on real data
  (encrypted or compressed); skipped unless one parses.
- `brain/<id>/**`: the conversation's working folder. `.system_generated/logs/*.jsonl`
  (and `chunks/`) are readable transcripts `{step_index, source, type, status, content,
  thinking, tool_calls, ...}` and get exact kinds; `messages/*.json` are agent-to-agent
  messages; `steps/N/*.txt` and `tasks/*.log` are tool output; other text files (artifacts,
  scratch, uploads) are one `{"text"}` record per file (`{"tool_output"}` for
  steps/tasks output). Images and audio are skipped.

Not exported: `cli.log`, `log/`, `settings.json`, `jetski_state.pbtxt` (app settings), OAuth
tokens, and the desktop app's VS Code-style `User/globalStorage/state.vscdb` (not verified).
"""
import json
import os
from typing import Iterator, Tuple

from .base import Reader, Source
from ._shared import decode_proto, parse_pbtxt, sqlite_rows, walk

ROOTS = ("antigravity-cli", "antigravity", "antigravity-ide")
_MEDIA = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".ico", ".mp3", ".wav", ".ogg", ".m4a",
          ".mp4", ".mov", ".webm", ".pdf", ".zip", ".gz", ".tar", ".db", ".sqlite", ".pb", ".bin",
          ".lock", ".so", ".exe", ".woff", ".woff2", ".ttf"}
_SUMMARY_TABLES = ["conversation_summaries", "conversation_parents", "conversations_fts_content"]

# steps.step_type -> {top field: kind}, and finer overrides on the second level.
_STEP_TOP = {14: {"19": "human"}, 15: {"20": "assistant"}, 132: {"140": "tool_result"}}
_STEP_SUB = {(15, "20", "3"): "thinking", (15, "20", "7"): "tool_input"}

_TRANSCRIPT = {
    "USER_INPUT": {"content": "human"},
    "PLANNER_RESPONSE": {"content": "assistant", "thinking": "thinking", "tool_calls": "tool_input"},
    "GENERIC": {"content": "tool_result", "error": "tool_result"},
}


def _is_binary(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError:
        return True
    if b"\0" in head:
        return True
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start < len(head) - 4  # a cut multi-byte char at the end is fine
    return False


def _proto_ok(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            d = decode_proto(fh.read())
    except OSError:
        return False
    return isinstance(d, dict) and set(d) != {"_bytes"}


def _keyed(d: dict, fields: dict) -> Iterator[Tuple[str, str]]:
    for k, v in d.items():
        yield "other", k
        yield from walk(v, fields.get(k, "other"))


def _step_payload(v, step_type) -> Iterator[Tuple[str, str]]:
    top = _STEP_TOP.get(step_type)
    if not top or not isinstance(v, dict):
        yield from walk(v, "other")
        return
    for k, x in v.items():
        yield "other", k
        kind = top.get(k)
        if kind is None:
            yield from walk(x, "other")
            continue
        for sub in (x if isinstance(x, list) else [x]):
            if isinstance(sub, dict):
                for k2, y in sub.items():
                    yield "other", k2
                    yield from walk(y, _STEP_SUB.get((step_type, k, k2), kind))
            else:
                yield from walk(sub, kind)


class AntigravityReader(Reader):
    name = "antigravity"

    def sources(self) -> Iterator[Source]:
        for rname in ROOTS:
            root = os.path.join(self.home, ".gemini", rname)
            if not os.path.isdir(root):
                continue
            yield from self._root(rname, root)

    def _src(self, rname, root, path):
        return Source(self.name, rname + "/" + os.path.relpath(path, root).replace(os.sep, "/"), path)

    def _root(self, rname, root):
        def files(sub):
            d = os.path.join(root, sub)
            try:
                return [os.path.join(d, f) for f in sorted(os.listdir(d)) if os.path.isfile(os.path.join(d, f))]
            except OSError:
                return []

        for p in files("conversations"):
            if p.endswith(".db") or (p.endswith(".pb") and _proto_ok(p)):
                yield self._src(rname, root, p)
        for p in files(""):
            f = os.path.basename(p)
            if f == "conversation_summaries.db" or (f.endswith(".pb") and _proto_ok(p)):
                yield self._src(rname, root, p)
        for p in files("annotations"):
            if p.endswith(".pbtxt"):
                yield self._src(rname, root, p)
        for p in files("implicit"):
            if p.endswith(".pb") and _proto_ok(p):
                yield self._src(rname, root, p)
        brain = os.path.join(root, "brain")
        for dirpath, dirnames, fnames in os.walk(brain):
            dirnames.sort()
            for f in sorted(fnames):
                p = os.path.join(dirpath, f)
                if os.path.splitext(f)[1].lower() in _MEDIA or os.path.islink(p) or _is_binary(p):
                    continue
                yield self._src(rname, root, p)

    def records(self, src: Source) -> Iterator[dict]:
        p = src.path
        base = os.path.basename(p)
        ext = os.path.splitext(p)[1].lower()
        if ext == ".db":
            tables = _SUMMARY_TABLES if base == "conversation_summaries.db" else None
            for table, row in sqlite_rows(p, tables, blob=decode_proto):
                yield {"table": table, "row": row}
        elif ext == ".pb":
            with open(p, "rb") as fh:
                yield {"proto": decode_proto(fh.read())}
        elif ext == ".pbtxt":
            with open(p, encoding="utf-8", errors="replace") as fh:
                yield {"pbtxt": parse_pbtxt(fh.read())}
        elif ext == ".jsonl":
            yield from super().records(src)
        elif ext == ".json":
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
            except ValueError:
                data = None
            if isinstance(data, dict):
                yield data
            elif isinstance(data, list):
                for x in data:
                    yield x if isinstance(x, dict) else {"_value": x}
            else:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    yield {"text": fh.read()}
        else:
            parts = src.rel.split("/")
            tool = ".system_generated" in parts and ("steps" in parts or "tasks" in parts)
            with open(p, encoding="utf-8", errors="replace") as fh:
                yield {("tool_output" if tool else "text"): fh.read()}

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if set(rec) == {"table", "row"} and isinstance(rec["row"], dict):
            yield "other", "table"
            yield "other", str(rec["table"])
            yield "other", "row"
            row = rec["row"]
            st = row.get("step_type") if rec["table"] == "steps" else None
            for k, v in row.items():
                yield "other", k
                if k == "step_payload":
                    yield from _step_payload(v, st)
                else:
                    yield from walk(v, "other")
            return
        if set(rec) == {"tool_output"}:
            yield "other", "tool_output"
            yield from walk(rec["tool_output"], "tool_result")
            return
        t = rec.get("type")
        if "step_index" in rec and isinstance(t, str):
            yield from _keyed(rec, _TRANSCRIPT.get(t, {}))
            return
        yield from walk(rec, "other")


READER = AntigravityReader
