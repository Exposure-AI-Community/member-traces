"""Claude Code: ~/.claude/projects/<cwd-with-dashes>/<session>.jsonl, subagent transcripts under
<session>/subagents/, and the same layout under ~/.config/exposure/claude (exposure-claude) or $CLAUDE_CONFIG_DIR.

Since v2.1.302 a transcript also records every API request (`api-request*` rows) and refers to messages by
content hash. Anonymizing changes the content, so `transform` recomputes those hashes: the export still
lets each model call be rebuilt exactly.
"""
import hashlib
import json
import os

from .base import Reader, Source, leaves

OWN_MARK = "mcp__plugin_member-traces_"      # sessions in which this tool's judges ran: never exported


def H(msg) -> str:
    return hashlib.sha256(json.dumps(msg, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8", "surrogatepass")).hexdigest()


def _family(name):
    if not name:
        return "tool_result"
    return "tool_result"


class ClaudeCode(Reader):
    name = "claude-code"

    def roots(self):
        seen = []
        for d in (os.environ.get("CLAUDE_CONFIG_DIR"), os.path.join(self.home, ".claude"), os.path.join(self.home, ".config", "exposure", "claude")):
            if d and os.path.isdir(os.path.join(d, "projects")) and os.path.realpath(d) not in [os.path.realpath(x) for x in seen]:
                seen.append(d)
        return seen

    def sources(self):
        for i, root in enumerate(self.roots()):
            prefix = "" if i == 0 else os.path.basename(os.path.dirname(root.rstrip("/"))) + "-" + os.path.basename(root.rstrip("/")) + "/"
            base = os.path.join(root, "projects")
            for dirpath, _dirs, files in os.walk(base):
                for f in files:
                    if f.endswith(".jsonl"):
                        p = os.path.join(dirpath, f)
                        yield Source(self.name, prefix + "projects/" + os.path.relpath(p, base), p)

    def skip(self, src: Source) -> bool:
        """True for this tool's own judging sessions (they hold raw candidates)."""
        mark = OWN_MARK.encode()
        try:
            with open(src.path, "rb") as fh:
                tail = b""
                for chunk in iter(lambda: fh.read(1 << 22), b""):
                    if mark in tail + chunk:
                        return True
                    tail = chunk[-64:]
        except OSError:
            return True
        return False

    def texts(self, rec):
        t = rec.get("type")
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = msg.get("content")
        if t == "assistant" and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    yield "assistant", b.get("text") or ""
                elif b.get("type") == "thinking":
                    yield "thinking", b.get("thinking") or ""
                elif b.get("type") == "tool_use":
                    for s in leaves(b.get("input")):
                        yield "tool_input", s
            for s in leaves(rec.get("wireToolInputs")):
                yield "tool_input", s
        elif t == "user":
            o = rec.get("origin")
            human = (isinstance(o, dict) and o.get("kind") == "human") or (o is None and rec.get("promptSource") in ("sdk", "typed", "queued") and not rec.get("isMeta"))
            if isinstance(content, str):
                yield ("human" if human else "other"), content
            elif isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        yield ("human" if human else "other"), b.get("text") or ""
                    elif b.get("type") == "tool_result":
                        for s in leaves(b.get("content")):
                            yield "tool_result", s
            for s in leaves(rec.get("toolUseResult")):
                yield "tool_result", s
        else:
            for s in leaves(rec):
                yield "other", s
            return
        for k in ("cwd", "gitBranch", "slug"):
            if isinstance(rec.get(k), str):
                yield "other", rec[k]

    @staticmethod
    def _wire(rows):
        """The assistant message as it was sent back to the API: all rows of one message id, tool inputs as on the wire."""
        blocks = []
        for r in rows:
            w = r.get("wireToolInputs") or {}
            for b in (r.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(w, dict) and b.get("id") in w:
                    b = dict(b, input=w[b["id"]])
                blocks.append(b)
        return {"role": "assistant", "content": blocks}

    def transform(self, src, scrub, out):
        remap = {}                # old message hash -> new message hash
        pending = {}              # assistant message id -> ([old rows], [new rows])
        stats = {"records": 0, "requests": 0, "unresolved_hashes": 0}

        def flush():
            for old_rows, new_rows in pending.values():
                remap[H(self._wire(old_rows))] = H(self._wire(new_rows))
            pending.clear()

        for rec in self.records(src):
            new = scrub(self.structural(rec))
            t = rec.get("type")
            if t == "api-request-blob" and isinstance(rec.get("message"), dict):
                nh = H(new.get("message"))
                remap[rec.get("hash")] = nh
                new["hash"] = nh
            elif t == "user" and isinstance(rec.get("message"), dict):
                remap[H(rec["message"])] = H(new["message"])
            elif t == "assistant" and isinstance(rec.get("message"), dict):
                om, nm = rec["message"], new["message"]
                remap[H({"role": "assistant", "content": om.get("content", [])})] = H({"role": "assistant", "content": nm.get("content", [])})
                p = pending.setdefault(om.get("id"), ([], []))
                p[0].append(rec)
                p[1].append(new)
            elif t == "api-request":
                flush()
                stats["requests"] += 1
                tail = []
                for h in rec.get("tail") or []:
                    if h in remap:
                        tail.append(remap[h])
                    else:
                        tail.append(h)
                        stats["unresolved_hashes"] += 1
                new["tail"] = tail
            out.write(json.dumps(new, ensure_ascii=False, separators=(",", ":")) + "\n")
            stats["records"] += 1
        return stats


READER = ClaudeCode
