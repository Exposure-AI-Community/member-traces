"""Aider (pip aider-chat, binary `aider`).

Aider keeps no central store: it writes plain-text history files into each project it runs in (the git
root, else the current directory). Verified against Aider-AI/aider main (0.86.3.dev): aider/args.py
("History Files" group), aider/io.py (InputOutput.__init__, user_input, ai_output, _tool_message,
tool_output, confirm_ask/prompt_ask, append_chat_history, add_to_input_history, log_llm_history),
aider/coders/base_coder.py (send: "TO LLM" / "LLM RESPONSE"), aider/utils.py (format_messages,
format_content) and prompt_toolkit 3 history.FileHistory.store_string. Same layout on Linux, macOS and
Windows. Locations can be overridden with --chat-history-file / --input-history-file /
--llm-history-file, i.e. AIDER_CHAT_HISTORY_FILE, AIDER_INPUT_HISTORY_FILE, AIDER_LLM_HISTORY_FILE
(configargparse prefix AIDER_) or .aider.conf.yml; files moved that way are not found here.

- `.aider.chat.history.md` (default on): Markdown. Each run appends `\\n# aider chat started at
  <YYYY-MM-DD HH:MM:SS>\\n\\n`; user input lines are `#### <line>  ` (one per input line, `<blank>` for
  empty); tool/info/warning/error lines and confirm/prompt answers are `> <text>  `; model replies are
  the raw reply text. Multi-line tool_output() calls only prefix their first line with `> `, so later
  lines of those read as assistant text here.
- `.aider.input.history` (default on): prompt_toolkit FileHistory, per entry `\\n# <datetime.now()>\\n`
  then `+<line>` per line of what was typed (commands like /add included).
- `.aider.llm.history` (off by default, name suggested by --help): per call `TO LLM <iso ts>` or
  `LLM RESPONSE <iso ts>` header line, then format_messages output: `-------` between messages, each
  content line as `<ROLE> <line>`.
"""
import os
import re
from typing import Iterator, Tuple

from .base import Reader, Source, leaves

NAMES = {".aider.chat.history.md": "chat", ".aider.input.history": "input", ".aider.llm.history": "llm"}
SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", "venv"}
MAX_DEPTH = 6

_START = re.compile(r"# aider chat started at (.*)\Z")
_LLM_HEAD = re.compile(r"(TO LLM|LLM RESPONSE) (\d{4}-\d\d-\d\dT\S+)\Z")
_ROLE_LINE = re.compile(r"([A-Z_]+)(?: (.*))?\Z", re.S)
_KIND = {"user": "human", "assistant": "assistant", "tool": "tool_result"}


def _chat(fh) -> Iterator[dict]:
    cur = None   # (type, [lines])

    def flush():
        if cur and cur[0] != "blank":
            lines = cur[1]
            while lines and not lines[-1].strip():
                lines.pop()
            if lines:
                return {"type": cur[0], "text": "\n".join(lines)}
        return None

    for raw in fh:
        line = raw.rstrip("\n")
        m = _START.match(line)
        if m:
            kind, text = "session", None
        elif line.startswith("#### ") or line == "####":
            kind, text = "user", line[5:].rstrip()
        elif line.startswith("> ") or line == ">":
            kind, text = "tool", line[2:].rstrip()
        elif not line.strip():
            kind, text = "blank", ""
        else:
            kind, text = "assistant", line
        if kind == "session":
            r = flush()
            if r:
                yield r
            cur = None
            yield {"type": "session", "started": m.group(1).strip()}
            continue
        if kind == "blank":
            if cur and cur[0] == "assistant":
                cur[1].append("")
            continue
        if cur and cur[0] == kind:
            cur[1].append(text)
        else:
            r = flush()
            if r:
                yield r
            cur = (kind, [text])
    r = flush()
    if r:
        yield r


def _input(fh) -> Iterator[dict]:
    ts, lines = None, None
    for raw in fh:
        line = raw.rstrip("\n")
        if line.startswith("+"):
            if lines is None:
                lines = []
            lines.append(line[1:])
            continue
        if lines is not None:
            yield {"type": "input", "timestamp": ts, "text": "\n".join(lines)}
            lines = None
        if line.startswith("# "):
            ts = line[2:].strip()
    if lines is not None:
        yield {"type": "input", "timestamp": ts, "text": "\n".join(lines)}


def _llm(fh) -> Iterator[dict]:
    entry = None

    def close(e):
        msgs = []
        for role, lines in e.pop("_msgs"):
            if lines:
                msgs.append({"role": role.lower() if role else None, "text": "\n".join(lines)})
        e["messages"] = msgs
        return e

    for raw in fh:
        line = raw.rstrip("\n")
        m = _LLM_HEAD.match(line)
        if m:
            if entry:
                yield close(entry)
            entry = {"type": "llm", "direction": m.group(1), "timestamp": m.group(2), "_msgs": []}
            continue
        if entry is None:
            if line.strip():
                yield {"_unparsed": line}
            continue
        msgs = entry["_msgs"]
        if line == "-------":
            msgs.append([None, []])
            continue
        rm = _ROLE_LINE.match(line)
        role, text = (rm.group(1), rm.group(2) or "") if rm else (None, line)
        if not msgs or (rm and msgs[-1][0] not in (None, role)):
            msgs.append([None, []])
        if msgs[-1][0] is None and rm:
            msgs[-1][0] = role
        msgs[-1][1].append(text)
    if entry:
        yield close(entry)


def _tagged(v, kind) -> Iterator[Tuple[str, str]]:
    for s in leaves(v):
        yield kind, s


class AiderReader(Reader):
    name = "aider"

    def sources(self) -> Iterator[Source]:
        home = os.path.abspath(self.home)
        if not os.path.isdir(home):
            return
        found = []
        base_depth = home.rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, filenames in os.walk(home, onerror=lambda e: None, followlinks=False):
            depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
            if depth >= MAX_DEPTH:
                dirnames[:] = []
            else:
                dirnames[:] = sorted(d for d in dirnames
                                     if not d.startswith(".") and d not in SKIP_DIRS
                                     and not os.path.islink(os.path.join(dirpath, d)))
            for f in sorted(filenames):
                if f in NAMES:
                    p = os.path.join(dirpath, f)
                    if os.path.isfile(p) and not os.path.islink(p):
                        found.append(p)
        for p in found:
            yield Source(self.name, os.path.relpath(p, home).replace(os.sep, "/"), p)

    def records(self, src: Source) -> Iterator[dict]:
        parse = {"chat": _chat, "input": _input, "llm": _llm}[NAMES[os.path.basename(src.path)]]
        with open(src.path, encoding="utf-8", errors="replace") as fh:
            yield from parse(fh)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t = rec.get("type")
        for k, v in rec.items():
            yield "other", k
            if k == "text" and t in _KIND:
                yield from _tagged(v, _KIND[t])
            elif k == "text" and t == "input":
                yield from _tagged(v, "human")
            elif k == "messages" and t == "llm" and isinstance(v, list):
                for m in v:
                    if not isinstance(m, dict):
                        yield from _tagged(m, "other")
                        continue
                    kind = {"user": "human", "assistant": "assistant", "tool": "tool_result"}.get(m.get("role"), "other")
                    for mk, mv in m.items():
                        yield "other", mk
                        yield from _tagged(mv, kind if mk == "text" else "other")
            else:
                yield from _tagged(v, "other")


READER = AiderReader
