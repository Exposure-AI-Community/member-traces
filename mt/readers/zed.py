"""Zed editor: the agent panel's threads (threads.db) and the old text threads (conversations/).

Verified against zed-industries/zed main at e67381a803f6 (2026-12-13), plus the commits named below.

Where (crates/paths/src/paths.rs, `data_dir()` / `config_dir()` / `state_dir()`):
- data dir: macOS `~/Library/Application Support/Zed`, Linux/FreeBSD `$XDG_DATA_HOME/zed` (default
  `~/.local/share/zed`; Flatpak `~/.var/app/dev.zed.Zed{,Preview,Nightly,Dev}/data/zed`), Windows
  `%LOCALAPPDATA%\\Zed`. `--user-data-dir` moves everything; such a folder is not searched.
- Agent threads: `<data dir>/threads/threads.db` (crates/agent/src/db.rs, `ThreadsDatabase::new`), SQLite
  table `threads(id, parent_id, folder_paths, folder_paths_order, summary, updated_at, created_at,
  data_type, data)`. `data_type` is "zstd" (zstd-compressed JSON, what Zed writes today) or "json"
  (plain JSON, rows from older builds). Release channels share this one file.
- The thread JSON is `DbThread` flattened with `version` ("0.3.0"): title, messages, updated_at,
  detailed_summary, initial_project_snapshot, model, profile, subagent_context, draft_prompt (ACP
  content blocks the person was still typing), ... Each message is a serde externally tagged
  `crate::Message` (crates/agent/src/thread.rs): `{"User": {id, content: [{"Text": s} |
  {"Mention": {uri, content}} | {"Image": {source}}]}}`, `{"Agent": {content: [{"Text": s} |
  {"Thinking": {text, signature}} | {"RedactedThinking": s} | {"ToolUse": {id, name, raw_input, input,
  is_input_complete, thought_signature}}], tool_results: {id: {tool_use_id, tool_name, is_error,
  content, output}}, reasoning_details}}` (crates/language_model_core: LanguageModelToolUse,
  LanguageModelToolResult), `"Resume"`, `{"Compaction": {"Summary": s} | {"ProviderNative": ...}}`.
- Rows saved before the native agent (crates/agent/src/legacy_thread.rs, versions "0.1.0"/"0.2.0" or
  none) hold `{role, segments: [{type: text|thinking, text} | {type: RedactedThinking, data}],
  tool_uses: [{id, name, input}], tool_results: [{tool_use_id, content, output}], context}` messages,
  or the oldest `{role, text, tool_uses, tool_results}`. Zed upgrades them only when it loads them.
- Text threads (the pre-agent assistant panel, removed in 76c6004b27 "Remove text thread and slash
  command crates", 2026-03-31; `paths::text_threads_dir` at its parent 11efe82a1fa3):
  `<dir>/conversations/<summary> - <n>.zed.json`, where <dir> was the config dir on macOS
  (`~/.config/zed`), the data dir elsewhere, and from e2267aba12 (2026-02) the state dir
  (`~/.local/state/zed`, Flatpak `.../.local/state/zed`) unless the old folder existed. Before 2024
  (crates/util/src/paths.rs at ac30ded80e21) it was `~/.config/zed/conversations` on every platform.
  JSON `SavedTextThread` (crates/assistant_text_thread/src/text_thread.rs at 11efe82a1fa3): one
  `text` buffer plus `messages: [{id, start, metadata: {role, status, timestamp}}]` ("0.4.0"; before
  that the role sat in `message_metadata[id]`). The reader cuts `text` into each message as `text`
  so each turn can be tagged by its role.
- Not read: the LMDB store `<data dir>/threads/threads-db.1.mdb` used before c874f1fa9d (2025-06-02,
  "Migrate thread storage to SQLite with zstd compression"). Zed migrated it into threads.db and
  deleted it on the first start of that version, and LMDB cannot be read with the standard library
  (scanning its pages would also return deleted threads from free pages), so it is skipped.

zstd: `compression.zstd` (Python 3.14+), else the `zstandard` package, else the `zstd` command. With
none of them a zstd row is kept without its thread and marked `"_undecoded"`. The database is read
from a private copy (`_shared.sqlite_rows`), never opened in place.
"""
import json
import os
import shutil
import subprocess
from typing import Callable, Iterator, List, Optional, Tuple

from .base import Reader, Source, leaves
from ._shared import sqlite_rows, walk

_FLATPAK_IDS = ("dev.zed.Zed", "dev.zed.ZedPreview", "dev.zed.ZedNightly", "dev.zed.ZedDev")
_ROLE = {"user": "human", "assistant": "assistant"}


# ---------------------------------------------------------------- zstd

def _decompressor() -> Optional[Callable[[bytes], bytes]]:
    """A function that inflates one zstd frame, or None when this machine has no way to."""
    try:
        from compression import zstd as _z   # Python 3.14+
        return _z.decompress
    except ImportError:
        pass
    try:
        import zstandard as _zs   # Zed's frames carry no content size, so stream them
        return lambda b: _zs.ZstdDecompressor().decompressobj().decompress(b)
    except ImportError:
        pass
    exe = shutil.which("zstd")
    if exe:
        def cli(b: bytes) -> bytes:
            return subprocess.run([exe, "-d", "-c", "-q"], input=b, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=True, timeout=120).stdout
        return cli
    return None


# ---------------------------------------------------------------- texts

def _other(v) -> Iterator[Tuple[str, str]]:
    for s in leaves(v):
        yield "other", s


def _user_part(p) -> Iterator[Tuple[str, str]]:
    if isinstance(p, dict) and len(p) == 1:
        (tag, body), = p.items()
        yield "other", tag
        if tag == "Text":
            yield from walk(body, "human")
        elif tag == "Mention" and isinstance(body, dict):   # an attached file or selection
            for k, v in body.items():
                yield "other", k
                yield from walk(v, "tool_result" if k == "content" else "other")
        else:
            yield from _other(body)
    else:
        yield from walk(p, "human")


def _agent_part(p) -> Iterator[Tuple[str, str]]:
    if not (isinstance(p, dict) and len(p) == 1):
        yield from walk(p, "assistant")
        return
    (tag, body), = p.items()
    yield "other", tag
    if tag == "Text":
        yield from walk(body, "assistant")
    elif tag == "Thinking" and isinstance(body, dict):
        for k, v in body.items():
            yield "other", k
            yield from walk(v, "thinking" if k == "text" else "other")
    elif tag == "RedactedThinking":
        yield from walk(body, "thinking")
    elif tag == "ToolUse" and isinstance(body, dict):
        for k, v in body.items():
            yield "other", k
            yield from walk(v, "tool_input" if k in ("raw_input", "input") else "other")
    else:
        yield from _other(body)


def _tool_result(r) -> Iterator[Tuple[str, str]]:
    if not isinstance(r, dict):
        yield from walk(r, "tool_result")
        return
    for k, v in r.items():
        yield "other", k
        yield from walk(v, "tool_result" if k in ("content", "output") else "other")


def _message(m) -> Iterator[Tuple[str, str]]:
    if not isinstance(m, dict):
        yield from _other(m)   # "Resume"
        return
    if "role" in m:            # legacy_thread.rs shapes
        kind = _ROLE.get(m.get("role"), "other")
        for k, v in m.items():
            yield "other", k
            if k == "text":
                yield from walk(v, kind)
            elif k == "segments" and isinstance(v, list):
                for seg in v:
                    if not isinstance(seg, dict):
                        yield from walk(seg, kind)
                        continue
                    t = seg.get("type")
                    for sk, sv in seg.items():
                        yield "other", sk
                        if sk in ("text", "data"):
                            yield from walk(sv, "thinking" if t in ("thinking", "RedactedThinking") else kind)
                        else:
                            yield from _other(sv)
            elif k == "tool_uses" and isinstance(v, list):
                for u in v:
                    if isinstance(u, dict):
                        for uk, uv in u.items():
                            yield "other", uk
                            yield from walk(uv, "tool_input" if uk == "input" else "other")
                    else:
                        yield from walk(u, "tool_input")
            elif k == "tool_results" and isinstance(v, list):
                for r in v:
                    yield from _tool_result(r)
            elif k == "context":   # text of attached files
                yield from walk(v, "tool_result")
            else:
                yield from _other(v)
        return
    for tag, body in m.items():
        yield "other", tag
        if tag == "User" and isinstance(body, dict):
            for k, v in body.items():
                yield "other", k
                if k == "content" and isinstance(v, list):
                    for p in v:
                        yield from _user_part(p)
                else:
                    yield from _other(v)
        elif tag == "Agent" and isinstance(body, dict):
            for k, v in body.items():
                yield "other", k
                if k == "content" and isinstance(v, list):
                    for p in v:
                        yield from _agent_part(p)
                elif k == "tool_results" and isinstance(v, dict):
                    for rid, r in v.items():
                        yield "other", rid
                        yield from _tool_result(r)
                elif k == "reasoning_details":
                    yield from walk(v, "thinking")
                else:
                    yield from _other(v)
        elif tag == "Compaction" and isinstance(body, dict):
            for ck, cv in body.items():
                yield "other", ck
                yield from walk(cv, "assistant" if ck == "Summary" else "other")
        else:
            yield from _other(body)


def _thread(t) -> Iterator[Tuple[str, str]]:
    if not isinstance(t, dict):
        yield from _other(t)
        return
    for k, v in t.items():
        yield "other", k
        if k == "messages" and isinstance(v, list):
            for m in v:
                yield from _message(m)
        elif k == "draft_prompt":
            yield from walk(v, "human")
        elif k == "detailed_summary":
            yield from walk(v, "assistant")
        elif k == "detailed_summary_state" and isinstance(v, dict):
            yield from walk(v, "assistant")
        else:
            yield from _other(v)


def _text_thread(rec: dict) -> Iterator[Tuple[str, str]]:
    meta = rec.get("message_metadata") if isinstance(rec.get("message_metadata"), dict) else {}
    for k, v in rec.items():
        yield "other", k
        if k == "messages" and isinstance(v, list):
            for m in v:
                if not isinstance(m, dict):
                    yield from _other(m)
                    continue
                role = _role_of(m, meta)
                for mk, mv in m.items():
                    yield "other", mk
                    yield from walk(mv, _ROLE.get(role, "other") if mk == "text" else "other")
        elif k == "text":   # not cut into messages
            yield from walk(v, "human")
        else:
            yield from _other(v)


def _role_of(m: dict, meta: dict) -> Optional[str]:
    md = m.get("metadata")
    if isinstance(md, dict) and isinstance(md.get("role"), str):
        return md["role"]
    md = meta.get(json.dumps(m.get("id"))) or meta.get(str(m.get("id")))
    if isinstance(md, dict) and isinstance(md.get("role"), str):
        return md["role"]
    return None


def _split_text(doc: dict) -> dict:
    """Cut a text thread's `text` buffer into its messages (lossless: the slices join back to it)."""
    text, msgs = doc.get("text"), doc.get("messages")
    if not isinstance(text, str) or not isinstance(msgs, list) or not msgs:
        return doc
    if not all(isinstance(m, dict) and isinstance(m.get("start"), int) and 0 <= m["start"] <= len(text)
               for m in msgs):
        return doc
    starts = sorted({m["start"] for m in msgs} | {len(text)})
    if starts[0] != 0:
        return doc
    nxt = {a: b for a, b in zip(starts, starts[1:])}
    seen = set()
    out_msgs = []
    for m in msgs:
        m = dict(m)
        s = m["start"]
        m["text"] = "" if s in seen else text[s:nxt.get(s, len(text))]
        seen.add(s)
        out_msgs.append(m)
    out = {k: v for k, v in doc.items() if k != "text"}
    out["messages"] = out_msgs
    out["_text_split"] = True
    return out


# ---------------------------------------------------------------- reader

class ZedReader(Reader):
    name = "zed"

    def _real_home(self) -> bool:
        return os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~"))

    def _roots(self) -> Tuple[List[str], List[str]]:
        """(data dirs, other dirs that may hold `conversations/`)."""
        h = self.home
        data = [os.path.join(h, "Library", "Application Support", "Zed"),
                os.path.join(h, ".local", "share", "zed"),
                os.path.join(h, "AppData", "Local", "Zed")]
        conv = [os.path.join(h, ".config", "zed"),            # macOS config dir; every platform before 2024
                os.path.join(h, ".local", "state", "zed"),     # Linux state dir (2026)
                os.path.join(h, ".local", "state", "Zed")]     # macOS state dir (2026)
        for app in _FLATPAK_IDS:
            base = os.path.join(h, ".var", "app", app)
            data += [os.path.join(base, "data", "zed"), os.path.join(base, "data")]   # before Apr 2025: no "zed"
            conv += [os.path.join(base, "config", "zed"), os.path.join(base, "config"),
                     os.path.join(base, ".local", "state", "zed")]
        if self._real_home():   # env overrides only for the real user, so a fixture never reads this machine
            env = os.environ
            for var, sub, lst in (("XDG_DATA_HOME", "zed", data), ("LOCALAPPDATA", "Zed", data),
                                  ("XDG_CONFIG_HOME", "zed", conv), ("XDG_STATE_HOME", "zed", conv)):
                v = env.get(var)
                if v and os.path.isabs(v):
                    lst.append(os.path.join(v, sub))
        return data, conv

    def _rel(self, p: str) -> str:
        home = os.path.abspath(self.home)
        ap = os.path.abspath(p)
        if ap.startswith(home + os.sep):
            return os.path.relpath(ap, home).replace(os.sep, "/")
        return "zed-elsewhere/" + "/".join(ap.replace(os.sep, "/").strip("/").split("/")[-4:])

    def sources(self) -> Iterator[Source]:
        data, conv = self._roots()
        seen = set()
        found = []

        def add(p):
            rp = os.path.realpath(p)
            if rp not in seen and os.path.isfile(p):
                seen.add(rp)
                found.append(p)

        for d in data:
            add(os.path.join(d, "threads", "threads.db"))
        for d in data + conv:
            cd = os.path.join(d, "conversations")
            try:
                names = sorted(os.listdir(cd))
            except OSError:
                continue
            for f in names:
                if f.endswith(".json"):
                    add(os.path.join(cd, f))
        for p in found:
            yield Source(self.name, self._rel(p), p)

    def records(self, src: Source) -> Iterator[dict]:
        if src.path.endswith(".db"):
            yield from self._db_records(src.path)
            return
        try:
            with open(src.path, encoding="utf-8", errors="replace") as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as e:
            yield {"_unparsed": str(e)}
            return
        if isinstance(doc, dict):
            yield _split_text(doc)
        else:
            yield {"_value": doc}

    def _db_records(self, path: str) -> Iterator[dict]:
        inflate = _decompressor()
        for table, row in sqlite_rows(path, tables=["threads"], blob=lambda b: b):
            if table == "_error":
                yield dict(row, table=table)
                continue
            rec = {"table": table}
            data = row.pop("data", None)
            rec.update(row)
            paths = row.get("folder_paths")
            if isinstance(paths, str) and paths:
                rec["cwd"] = paths.split("\n")[0]
            rec["thread"] = None
            if isinstance(data, str):
                data = data.encode("utf-8")
            if isinstance(data, (dict, list)):    # TEXT column already parsed by sqlite_rows
                rec["thread"] = data
            elif isinstance(data, bytes):
                if row.get("data_type") == "zstd":
                    if inflate is None:
                        rec["_undecoded"] = {"bytes": len(data), "reason": "no zstd decompressor"}
                        yield rec
                        continue
                    try:
                        data = inflate(data)
                    except Exception as e:   # corrupt frame, CLI failure
                        rec["_undecoded"] = {"bytes": len(data), "reason": "zstd: %s" % e}
                        yield rec
                        continue
                try:
                    rec["thread"] = json.loads(data.decode("utf-8", "replace"))
                except ValueError as e:
                    rec["_undecoded"] = {"bytes": len(data), "reason": "json: %s" % e}
            yield rec

    def structural(self, rec: dict) -> dict:
        rec = super().structural(rec)
        return _drop_opaque(rec)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        if "thread" in rec or rec.get("table") == "threads":
            for k, v in rec.items():
                yield "other", k
                if k == "thread":
                    yield from _thread(v)
                else:
                    yield from _other(v)
        elif "messages" in rec and ("text" in rec or rec.get("_text_split")):
            yield from _text_thread(rec)
        else:
            yield from _other(rec)


def _drop_opaque(v):
    """Zed-specific opaque values: tool-call thought signatures and redacted thinking."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k == "thought_signature" and isinstance(x, str):
                out[k] = ""
            elif k == "RedactedThinking" and isinstance(x, str):
                out[k] = ""
            elif k == "data" and v.get("type") == "RedactedThinking" and isinstance(x, str):
                out[k] = ""
            else:
                out[k] = _drop_opaque(x)
        return out
    if isinstance(v, list):
        return [_drop_opaque(x) for x in v]
    return v


READER = ZedReader
