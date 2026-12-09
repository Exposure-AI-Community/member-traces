"""MCP server (stdio) that exposes the member-traces engine to Claude Code.

Run as `python3 -m mt.server`. Standard library only, Python 3.9+.

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (MCP stdio transport,
initialize-handshake era, revisions 2024-11-05 .. 2025-11-25). Nothing but protocol
messages is written to stdout; logs go to stderr.

The model connected to this server is a judge only: it sees candidate strings and says
what they are. The engine (`mt.api`) does every scan, replacement and check. Uploading is
gated on a person's explicit click through MCP elicitation; the model cannot approve it.
"""
import importlib
import json
import os
import re
import sys
import threading

SERVER_NAME = "member-traces"
SERVER_VERSION = "0.1.0"
SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

# Claude Code warns above 10,000 tokens of MCP output and cuts at 25,000 by default
# (https://code.claude.com/docs/en/mcp.md#mcp-output-limits-and-warnings).
BATCH_CHAR_CAP = 24000
ELICIT_TIMEOUT_S = 30 * 60

QUEUES = ("candidates", "read", "audit")
VERDICT_TYPES = ("person", "address", "secret", "handle", "other_pii", "not_sensitive")
MATCH_MODES = ("anywhere", "capitalized")

UPLOAD_CMD = "python3 %s upload" % os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cli.py")
NO_ELICITATION_TEXT = (
    "Nothing was uploaded. Uploading needs the person's own approval, and this client "
    "cannot ask them from here. Tell the person to open a terminal in the plugin folder "
    "and run:  " + UPLOAD_CMD + "  (it shows what will be sent and asks before sending)."
)


def log(*parts):
    print("[mt.server]", *parts, file=sys.stderr, flush=True)


def _api():
    # Looked up on every call so a test (or a reload) can swap the module in sys.modules.
    return importlib.import_module("mt.api")


# ---------------------------------------------------------------- secret masking

_SECRET_FLAGS = ("type", "hint", "kind", "category", "class")
_SECRET_FIELDS = ("value", "text", "raw", "match", "secret", "token", "original", "example")
_TOKEN_SHAPES = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\b(?:sk-[A-Za-z0-9_\-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"
    r"|\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s/@]+@"
)


def mask(value):
    """First 4 characters plus the length: enough to recognise, not enough to use."""
    s = str(value)
    return "%s…(%d chars)" % (s[:4], len(s))


def _mask_shapes(s):
    return _TOKEN_SHAPES.sub(lambda m: mask(m.group(0)), s)


def sanitize(obj, secret=False):
    """Copy of `obj` with every value flagged as a secret masked, and any string that has
    the shape of a well-known credential masked as a second line of defence."""
    if isinstance(obj, dict):
        flagged = secret or any(
            isinstance(obj.get(k), str) and obj.get(k).lower() in ("secret", "secrets", "credential")
            for k in _SECRET_FLAGS
        ) or obj.get("is_secret") is True
        out = {}
        for k, v in obj.items():
            key_secret = str(k).lower() in ("secret", "secrets", "credential", "credentials")
            if flagged and k in _SECRET_FIELDS and isinstance(v, str):
                out[k] = mask(v)
            else:
                out[k] = sanitize(v, key_secret)
        return out
    if isinstance(obj, list):
        return [sanitize(v, secret) for v in obj]
    if isinstance(obj, str):
        return mask(obj) if secret else _mask_shapes(obj)
    return obj


# ---------------------------------------------------------------- tool definitions

def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_NO_ARGS = _schema({})

TOOLS = [
    {
        "name": "status",
        "title": "Engine status",
        "description": (
            "Read where the anonymization run stands. Call it first, and call it again every 20-30 "
            "seconds while a scan, apply or verify job runs (those return at once and work in the "
            "background). Returns phase (new, scanning, scanned, judging, applying, applied, verified, "
            "failed), progress {done, total, note} of the running job, counts, queues (how many items "
            "wait in the candidates, read and audit queues for judges) and error. Contains no raw "
            "candidate values; secrets are masked."
        ),
        "inputSchema": _NO_ARGS,
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "scan",
        "title": "Start scan",
        "description": (
            "Start the scan job: the engine reads the person's coding-agent transcripts on this machine, "
            "finds secrets and fills the judging queues with candidate names, addresses and IDs. Returns "
            "at once with {started, reason}; the job takes minutes. Poll `status` until phase is "
            "'scanned' (or 'failed'). Writes nothing outside the engine's own state folder."
        ),
        "inputSchema": _NO_ARGS,
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "apply",
        "title": "Start apply",
        "description": (
            "Start the apply job: write the anonymized copy of the transcripts using every verdict "
            "submitted so far. Call it only when status shows every queue at 0. The originals are never "
            "modified. Returns at once with {started, reason}; poll `status` until phase is 'applied'."
        ),
        "inputSchema": _NO_ARGS,
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "verify",
        "title": "Start verify",
        "description": (
            "Start the verify job: an independent check that every known secret and name is gone from "
            "the anonymized copy. Call it after phase is 'applied'. Returns at once; poll `status` until "
            "phase is 'verified' (clean) or until status shows leftovers in the audit queue, which then "
            "need an audit judging round and another `apply`."
        ),
        "inputSchema": _NO_ARGS,
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "next_batch",
        "title": "Take a batch to judge",
        "description": (
            "For judge agents only. Take the next batch of items from one queue. 'candidates' items are "
            "{id, value, hint, contexts}: decide what each value is. 'read' and 'audit' items are "
            "{id, text}: read the whole text and report every sensitive string in it. Returns "
            "{batch_id, returned, remaining, items}; batch_id is null and items empty when the queue is "
            "empty. The result is capped at about 24,000 characters, so it may hold fewer items than n. "
            "After judging, call `submit` with the same batch_id. The main conversation must not call "
            "this: the items are raw personal data."
        ),
        "inputSchema": _schema({
            "queue": {"type": "string", "enum": list(QUEUES), "description": "Which queue to drain."},
            "n": {"type": "integer", "minimum": 1, "maximum": 200, "default": 40,
                  "description": "Most items wanted; the server may return fewer."},
        }, ["queue"]),
        "annotations": {"readOnlyHint": False, "openWorldHint": False},
    },
    {
        "name": "submit",
        "title": "Submit verdicts",
        "description": (
            "For judge agents only. Send the verdicts for a batch taken with `next_batch`. verdicts: one "
            "entry per candidate id {id, type, match?, person?}; type is person, address, secret, handle, "
            "other_pii or not_sensitive; match ('anywhere' default, or 'capitalized') is for persons "
            "only; person is an optional key that links spellings of one individual. found: sensitive "
            "strings spotted in read/audit text or near a candidate, each {value, type, match?, person?}, "
            "copied character for character (values that do not literally occur in the batch are "
            "rejected). Returns {accepted, rejected:[{id|value, why}]}. Fix and resubmit rejected entries "
            "if the reason allows."
        ),
        "inputSchema": _schema({
            "batch_id": {"type": "string"},
            "verdicts": {"type": "array", "default": [], "items": {
                "type": "object", "required": ["id", "type"],
                "properties": {
                    "id": {"type": "string"},
                    "type": {"type": "string", "enum": list(VERDICT_TYPES)},
                    "match": {"type": "string", "enum": list(MATCH_MODES)},
                    "person": {"type": "string"},
                }}},
            "found": {"type": "array", "default": [], "items": {
                "type": "object", "required": ["value", "type"],
                "properties": {
                    "value": {"type": "string"},
                    "type": {"type": "string", "enum": [t for t in VERDICT_TYPES if t != "not_sensitive"]},
                    "match": {"type": "string", "enum": list(MATCH_MODES)},
                    "person": {"type": "string"},
                }}},
        }, ["batch_id"]),
        "annotations": {"readOnlyHint": False, "openWorldHint": False},
    },
    {
        "name": "report",
        "title": "Report",
        "description": (
            "Get the result of the run: summary counts, the path of the local HTML report to show the "
            "person, the output folder, and `rotate`: the NAMES of credentials that appeared in the "
            "transcripts and should be rotated, with how many places each was seen. Secrets are masked; "
            "never print anything but the names."
        ),
        "inputSchema": _NO_ARGS,
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "upload",
        "title": "Ask the person to upload",
        "description": (
            "Last step, only after status phase is 'verified'. Opens a dialog in which the PERSON (not "
            "you) sees what will be uploaded and where, and clicks to approve or refuse. Uploads only on "
            "their explicit approval. If the client cannot show the dialog, nothing is uploaded and the "
            "result says which terminal command the person can run instead. Returns {uploaded, bytes, "
            "where, reason} or the reason nothing was sent. Do not retry after a refusal unless the "
            "person asks."
        ),
        "inputSchema": _schema({
            "url": {"type": "string", "description": "Upload destination; omit for the default."},
            "label": {"type": "string", "description": "Optional label for the donation."},
        }),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    """Reported to the model as a tool result with isError: true."""


# ---------------------------------------------------------------- server

class Server:
    def __init__(self, infile, outfile):
        self.infile = infile
        self.outfile = outfile
        self.write_lock = threading.Lock()
        self.client_caps = {}
        self.protocol = None
        self.pending = {}  # our outgoing request id -> [Event, response]
        self.pending_lock = threading.Lock()
        self.next_id = 0
        self.overflow = {}  # queue -> {"batch_id", "items"} not yet shown because of the size cap
        self.avg_item = {}  # queue -> average item size in characters, to size the next request
        self.state_lock = threading.Lock()
        self.closed = False
        self.threads = []

    # --- wire
    def send(self, msg):
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        with self.write_lock:
            self.outfile.write(line + "\n")
            self.outfile.flush()

    def reply(self, rid, result=None, error=None):
        msg = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    def request_client(self, method, params, timeout):
        """Send a request to the client and wait for its response (None on timeout/close)."""
        with self.pending_lock:
            self.next_id += 1
            rid = "mt-%d" % self.next_id
            slot = [threading.Event(), None]
            self.pending[rid] = slot
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        slot[0].wait(timeout)
        with self.pending_lock:
            self.pending.pop(rid, None)
        return slot[1]

    def serve(self):
        for raw in self.infile:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                self.reply(None, error={"code": -32700, "message": "Parse error"})
                continue
            if not isinstance(msg, dict):
                self.reply(None, error={"code": -32600, "message": "Invalid Request: batches are not supported"})
                continue
            if "method" not in msg:
                self._on_response(msg)
                continue
            if "id" not in msg:
                self._on_notification(msg)
                continue
            # Requests run on their own thread so a tool waiting on the person (upload)
            # never blocks pings or the response that unblocks it.
            t = threading.Thread(target=self._on_request, args=(msg,), daemon=True)
            self.threads.append(t)
            t.start()
        self.closed = True
        with self.pending_lock:
            for slot in self.pending.values():
                slot[0].set()
        for t in self.threads:
            t.join(timeout=5)

    def _on_response(self, msg):
        with self.pending_lock:
            slot = self.pending.get(msg.get("id"))
        if slot is None:
            log("response to unknown request id", msg.get("id"))
            return
        slot[1] = msg
        slot[0].set()

    def _on_notification(self, msg):
        method = msg.get("method")
        if method not in ("notifications/initialized", "notifications/cancelled",
                          "notifications/roots/list_changed"):
            log("ignored notification", method)

    def _on_request(self, msg):
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        try:
            if method == "initialize":
                self.reply(rid, self.initialize(params))
            elif method == "ping":
                self.reply(rid, {})
            elif method == "tools/list":
                self.reply(rid, {"tools": TOOLS})
            elif method == "tools/call":
                name = params.get("name")
                if name not in TOOL_NAMES:
                    self.reply(rid, error={"code": -32602, "message": "Unknown tool: %s" % name})
                    return
                self.reply(rid, self.call_tool(name, params.get("arguments") or {}))
            else:
                # Includes `server/discover`, the probe of modern (2026-07-28) clients: any
                # non-modern error tells them to fall back to `initialize`.
                self.reply(rid, error={"code": -32601, "message": "Method not found: %s" % method})
        except Exception as e:  # never let one request kill the server
            log("internal error in", method, repr(e))
            self.reply(rid, error={"code": -32603, "message": "Internal error"})

    def initialize(self, params):
        asked = params.get("protocolVersion")
        self.protocol = asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        self.client_caps = params.get("capabilities") or {}
        info = params.get("clientInfo") or {}
        log("initialize from %s %s, protocol %s, elicitation=%s" % (
            info.get("name"), info.get("version"), self.protocol, "elicitation" in self.client_caps))
        return {
            "protocolVersion": self.protocol,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "title": "member-traces engine", "version": SERVER_VERSION},
            "instructions": (
                "Engine for anonymizing the person's own coding-agent transcripts. Follow the "
                "member-traces donate skill. Only judge subagents call next_batch and submit; never "
                "print candidate values or secrets in the conversation. Upload needs the person's click."
            ),
        }

    # --- tools
    def call_tool(self, name, args):
        try:
            payload = getattr(self, "tool_" + name)(args)
            return {"content": [{"type": "text", "text": payload if isinstance(payload, str)
                                 else json.dumps(payload, ensure_ascii=False, indent=1)}]}
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except Exception as e:
            log("tool", name, "failed:", repr(e))
            return {"content": [{"type": "text", "text": _mask_shapes(
                "The engine failed in %s: %s: %s" % (name, type(e).__name__, e))}], "isError": True}

    def tool_status(self, args):
        return sanitize(_api().status())

    def _start(self, job, wait_for):
        res = _api().start(job)
        out = sanitize(dict(res))
        out["next"] = ("Poll `status` every 20-30 seconds until phase is %s or 'failed'." % wait_for
                       if res.get("started") else "Not started; read `reason` and call `status`.")
        return out

    def tool_scan(self, args):
        return self._start("scan", "'scanned'")

    def tool_apply(self, args):
        return self._start("apply", "'applied'")

    def tool_verify(self, args):
        return self._start("verify", "'verified'")

    def tool_next_batch(self, args):
        queue = args.get("queue")
        if queue not in QUEUES:
            raise ToolError("queue must be one of: %s" % ", ".join(QUEUES))
        try:
            n = int(args.get("n", 40))
        except (TypeError, ValueError):
            raise ToolError("n must be an integer")
        n = max(1, min(n, 200))

        with self.state_lock:
            held = self.overflow.pop(queue, None)
        if held:
            batch_id, items, remaining = held["batch_id"], held["items"], held["remaining"]
            items = items[:n] + []  # copy
            rest = held["items"][len(items):]
        else:
            avg = self.avg_item.get(queue)
            if avg:  # ask for no more than is likely to fit
                n = max(1, min(n, int(BATCH_CHAR_CAP * 0.9 // avg)))
            res = _api().next_batch(queue, n)
            batch_id, items, remaining = res.get("batch_id"), list(res.get("items") or []), res.get("remaining", 0)
            rest = []
            if items:
                size = sum(len(json.dumps(i, ensure_ascii=False)) for i in items)
                self.avg_item[queue] = max(1.0, size / float(len(items)))

        shown, truncated = self._fit(items)
        rest = items[len(shown):] + rest
        if rest:
            with self.state_lock:
                self.overflow[queue] = {"batch_id": batch_id, "items": rest, "remaining": remaining}
        note = "Judge every item, then call submit with batch_id %s." % json.dumps(batch_id)
        if rest:
            note += (" %d more items of this same batch were held back to keep this result small; the "
                     "next next_batch call on this queue returns them under the same batch_id." % len(rest))
        if truncated:
            note += " Item %s was too long and was cut; report only strings you can see." % ", ".join(truncated)
        if not batch_id and not shown:
            note = "Queue is empty."
        return {"batch_id": batch_id, "queue": queue, "returned": len(shown),
                "remaining": remaining + len(rest), "note": note, "items": shown}

    @staticmethod
    def _fit(items):
        """Leading items that fit in the size cap (at least one, cut if it alone is too big)."""
        budget = BATCH_CHAR_CAP - 600  # envelope and note
        shown, truncated, used = [], [], 0
        for item in items:
            size = len(json.dumps(item, ensure_ascii=False, indent=1)) + 2
            if used + size <= budget:
                shown.append(item)
                used += size
                continue
            if not shown:  # a single oversized item: cut its long text fields
                cut = dict(item)
                over = size - budget
                for key in ("text", "value"):
                    if isinstance(cut.get(key), str) and len(cut[key]) > over:
                        cut[key] = cut[key][:len(cut[key]) - over - 200]
                        cut["truncated"] = True
                        break
                if "contexts" in cut and isinstance(cut["contexts"], list):
                    while len(json.dumps(cut, ensure_ascii=False, indent=1)) > budget and cut["contexts"]:
                        cut["contexts"] = cut["contexts"][:-1]
                        cut["truncated"] = True
                shown.append(cut)
                truncated.append(str(item.get("id")))
            break
        return shown, truncated

    def tool_submit(self, args):
        batch_id = args.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id:
            raise ToolError("batch_id is required: use the batch_id next_batch returned.")
        verdicts, found = args.get("verdicts") or [], args.get("found") or []
        if not isinstance(verdicts, list) or not isinstance(found, list):
            raise ToolError("verdicts and found must be arrays.")
        bad = []
        for v in verdicts:
            if not isinstance(v, dict) or "id" not in v or v.get("type") not in VERDICT_TYPES:
                bad.append({"id": (v or {}).get("id") if isinstance(v, dict) else None,
                            "why": "each verdict needs id and a type from %s" % ", ".join(VERDICT_TYPES)})
            elif v.get("match") not in (None,) + MATCH_MODES:
                bad.append({"id": v.get("id"), "why": "match must be 'anywhere' or 'capitalized'"})
        for f in found:
            if not isinstance(f, dict) or not isinstance(f.get("value"), str) or not f.get("value") \
                    or f.get("type") not in VERDICT_TYPES or f.get("type") == "not_sensitive":
                bad.append({"value": (f or {}).get("value") if isinstance(f, dict) else None,
                            "why": "each found entry needs a non-empty value and a sensitive type"})
        if bad:
            return {"accepted": 0, "rejected": bad,
                    "note": "Nothing was submitted. Fix these entries and call submit again."}
        return _api().submit(batch_id, verdicts, found)

    def tool_report(self, args):
        rep = sanitize(_api().report())
        rep["rotate"] = [{"name": r.get("name"), "where": r.get("where")}
                         for r in (rep.get("rotate") or []) if isinstance(r, dict)]
        return rep

    def _form_elicitation_ok(self):
        el = self.client_caps.get("elicitation")
        if not isinstance(el, dict):
            return False
        # An empty object means form mode only (MCP 2025-11-25, client/elicitation).
        return not el or "form" in el

    def tool_upload(self, args):
        api = _api()
        st = api.status()
        if st.get("phase") != "verified":
            raise ToolError("Refused: upload is possible only after verify has passed (phase is %r, "
                            "must be 'verified'). Nothing was uploaded." % st.get("phase"))
        if not self._form_elicitation_ok():
            return {"uploaded": False, "reason": NO_ELICITATION_TEXT}
        url, label = args.get("url"), args.get("label")
        rep = sanitize(api.report())
        summary = rep.get("summary") or {}
        nbytes, nfiles = _folder_size(rep.get("out_dir"))
        sessions = summary.get("sessions", nfiles)
        where = url or summary.get("upload_url") or "the default member-traces donation endpoint"
        lines = [
            "Upload your anonymized coding-agent traces?",
            "",
            "What: %s sessions, %s, from %s" % (sessions, _human(nbytes), rep.get("out_dir")),
            "Verify: passed (%s)" % _short(st.get("counts")),
            "To: %s" % where,
        ]
        if label:
            lines.append("Label: %s" % label)
        lines += ["", "Local report you can open first: %s" % rep.get("html"),
                  "Nothing is sent unless you tick the box and accept."]
        resp = self.request_client("elicitation/create", {
            "mode": "form",
            "message": "\n".join(lines),
            "requestedSchema": {
                "type": "object",
                "properties": {"confirm": {
                    "type": "boolean", "title": "Yes, upload these anonymized traces",
                    "description": "Leave unticked or decline to keep everything on this machine.",
                    "default": False}},
                "required": ["confirm"],
            },
        }, ELICIT_TIMEOUT_S)
        if resp is None:
            return {"uploaded": False, "reason": "No answer from the person. " + NO_ELICITATION_TEXT}
        if "error" in resp:
            log("elicitation error", resp["error"])
            return {"uploaded": False, "reason": "The dialog could not be shown. " + NO_ELICITATION_TEXT}
        result = resp.get("result") or {}
        action = result.get("action")
        confirmed = (result.get("content") or {}).get("confirm") is True
        if action != "accept" or not confirmed:
            return {"uploaded": False, "reason": "The person did not approve the upload (%s). Nothing "
                    "was sent. They can run  " + UPLOAD_CMD + "  in a terminal later if they change "
                    "their mind." % ("accepted without ticking the box" if action == "accept" else action)}
        return sanitize(api.upload(url, label))


def _folder_size(path):
    total = files = 0
    if path and os.path.isdir(path):
        for root, _dirs, names in os.walk(path):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(root, n))
                    files += 1
                except OSError:
                    pass
    return total, files


def _human(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return str(n)


def _short(counts):
    if not isinstance(counts, dict) or not counts:
        return "no leftovers"
    return ", ".join("%s %s" % (k, v) for k, v in list(counts.items())[:8] if not isinstance(v, (dict, list)))


def main():
    # stdout carries protocol only: keep stray prints from library code off it.
    out = sys.stdout
    sys.stdout = sys.stderr
    inp = open(sys.stdin.fileno(), "r", encoding="utf-8", newline="\n", closefd=False)
    wire = open(out.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    Server(inp, wire).serve()


if __name__ == "__main__":
    main()
