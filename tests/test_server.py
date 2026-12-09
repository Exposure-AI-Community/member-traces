"""Tests for mt.server, driven over pipes with a fake mt.api injected through sys.modules."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mt import server  # noqa: E402

SECRET = "sk-live-0123456789abcdefABCDEF0123456789"


def make_fake_api(phase="scanned", out_dir=None):
    api = types.ModuleType("mt.api")
    api.calls = []
    api.phase = phase
    api.queue = {"candidates": [
        {"id": "c%d" % i, "value": "Name%d" % i, "hint": "name",
         "contexts": ["... said Name%d yesterday ..." % i]} for i in range(5)]}
    api.submitted = []
    api.uploaded = []

    def status():
        api.calls.append("status")
        return {"phase": api.phase, "progress": None,
                "counts": {"secrets": 1, "names": 5},
                "queues": {"candidates": len(api.queue.get("candidates", [])), "read": 0, "audit": 0},
                "error": None,
                "secrets": [{"type": "secret", "value": SECRET, "where": 3}],
                "note": "seen token " + SECRET}

    def start(job):
        api.calls.append("start:" + job)
        return {"started": True, "reason": ""}

    def next_batch(queue, n=40):
        api.calls.append("next_batch:%s:%d" % (queue, n))
        items = api.queue.get(queue, [])
        take, api.queue[queue] = items[:n], items[n:]
        return {"batch_id": ("b-%s-%d" % (queue, len(api.calls))) if take else None,
                "items": take, "remaining": len(api.queue[queue])}

    def submit(batch_id, verdicts, found=()):
        api.submitted.append((batch_id, verdicts, list(found)))
        return {"accepted": len(verdicts) + len(found), "rejected": []}

    def report():
        return {"summary": {"sessions": 7}, "rotate": [{"name": "OPENAI_API_KEY", "where": 2,
                                                        "value": SECRET, "type": "secret"}],
                "html": "/tmp/report.html", "out_dir": out_dir or "/nonexistent"}

    def upload(url, label):
        api.uploaded.append((url, label))
        return {"uploaded": True, "bytes": 123, "where": url or "default", "reason": ""}

    api.status, api.start, api.next_batch = status, start, next_batch
    api.submit, api.report, api.upload = submit, report, upload
    return api


class Client:
    """Talks to a Server running on a thread over two OS pipes."""

    def __init__(self, test):
        c2s_r, c2s_w = os.pipe()
        s2c_r, s2c_w = os.pipe()
        self.to_server = os.fdopen(c2s_w, "w", encoding="utf-8")
        self.from_server = os.fdopen(s2c_r, "r", encoding="utf-8")
        srv_in = os.fdopen(c2s_r, "r", encoding="utf-8")
        srv_out = os.fdopen(s2c_w, "w", encoding="utf-8")
        self.server = server.Server(srv_in, srv_out)
        self.thread = threading.Thread(target=self.server.serve, daemon=True)
        self.thread.start()
        self.next_id = 0
        self.elicit_answer = None
        self.elicitations = []
        test.addCleanup(self.close)

    def close(self):
        try:
            self.to_server.close()
        except OSError:
            pass
        self.thread.join(timeout=5)
        self.server.infile.close()
        self.server.outfile.close()
        self.from_server.close()

    def send(self, msg):
        self.to_server.write(json.dumps(msg) + "\n")
        self.to_server.flush()

    def request(self, method, params=None):
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        while True:
            line = self.from_server.readline()
            if not line:
                raise AssertionError("server closed the pipe")
            msg = json.loads(line)  # every stdout line must be one JSON-RPC message
            if msg.get("method") == "elicitation/create":
                self.elicitations.append(msg)
                self.send({"jsonrpc": "2.0", "id": msg["id"], "result": self.elicit_answer})
                continue
            if msg.get("id") == rid:
                return msg

    def initialize(self, caps=None):
        res = self.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": caps or {},
                                          "clientInfo": {"name": "test", "version": "0"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def call(self, name, args=None):
        res = self.request("tools/call", {"name": name, "arguments": args or {}})
        result = res["result"]
        text = result["content"][0]["text"]
        try:
            body = json.loads(text)
        except ValueError:
            body = text
        return result, body


class ServerTest(unittest.TestCase):
    def setUp(self):
        quiet, server.log = server.log, (lambda *a: None)
        self.addCleanup(setattr, server, "log", quiet)
        self.saved = sys.modules.get("mt.api")
        self.api = make_fake_api()
        sys.modules["mt.api"] = self.api

    def tearDown(self):
        if self.saved is None:
            sys.modules.pop("mt.api", None)
        else:
            sys.modules["mt.api"] = self.saved

    def test_initialize_and_list(self):
        c = Client(self)
        res = c.initialize()
        self.assertEqual(res["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(res["result"]["capabilities"], {"tools": {}})
        old = c.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
        self.assertEqual(old["result"]["protocolVersion"], "2024-11-05")
        unknown = c.request("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})
        self.assertEqual(unknown["result"]["protocolVersion"], server.SUPPORTED_VERSIONS[0])
        self.assertEqual(c.request("ping")["result"], {})
        names = [t["name"] for t in c.request("tools/list")["result"]["tools"]]
        self.assertEqual(sorted(names), sorted(["status", "scan", "apply", "verify", "next_batch",
                                                "submit", "report", "upload"]))
        probe = c.request("server/discover")  # modern-client probe: must get a non-modern error
        self.assertEqual(probe["error"]["code"], -32601)
        bad = c.request("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(bad["error"]["code"], -32602)

    def test_scan_returns_at_once(self):
        c = Client(self)
        c.initialize()
        _, body = c.call("scan")
        self.assertTrue(body["started"])
        self.assertIn("status", body["next"])
        self.assertIn("start:scan", self.api.calls)

    def test_judge_round_trip(self):
        c = Client(self)
        c.initialize()
        _, batch = c.call("next_batch", {"queue": "candidates", "n": 3})
        self.assertEqual(batch["returned"], 3)
        self.assertEqual(batch["remaining"], 2)
        verdicts = [{"id": i["id"], "type": "person", "match": "capitalized", "person": "p1"}
                    for i in batch["items"]]
        _, res = c.call("submit", {"batch_id": batch["batch_id"], "verdicts": verdicts,
                                   "found": [{"value": "Name0", "type": "person"}]})
        self.assertEqual(res["accepted"], 4)
        self.assertEqual(self.api.submitted[0][0], batch["batch_id"])
        _, invalid = c.call("submit", {"batch_id": batch["batch_id"],
                                       "verdicts": [{"id": "c0", "type": "maybe"}]})
        self.assertEqual(invalid["accepted"], 0)
        self.assertEqual(len(self.api.submitted), 1)
        _, rest = c.call("next_batch", {"queue": "candidates"})
        self.assertEqual(rest["returned"], 2)
        _, empty = c.call("next_batch", {"queue": "candidates"})
        self.assertIsNone(empty["batch_id"])
        self.assertEqual(empty["items"], [])

    def test_batch_size_cap(self):
        self.api.queue["read"] = [{"id": "r%d" % i, "text": ("word " * 1000)} for i in range(30)]
        c = Client(self)
        c.initialize()
        result, first = c.call("next_batch", {"queue": "read", "n": 30})
        self.assertLessEqual(len(result["content"][0]["text"]), server.BATCH_CHAR_CAP)
        self.assertLess(first["returned"], 30)
        self.assertEqual(first["returned"], len(first["items"]))
        self.assertIn("held back", first["note"])
        # the held-back items come back under the same batch id, nothing is lost
        seen = [i["id"] for i in first["items"]]
        batch_ids = {first["batch_id"]}
        while True:
            result, nxt = c.call("next_batch", {"queue": "read", "n": 30})
            self.assertLessEqual(len(result["content"][0]["text"]), server.BATCH_CHAR_CAP)
            if not nxt["items"]:
                break
            seen += [i["id"] for i in nxt["items"]]
            batch_ids.add(nxt["batch_id"])
        self.assertEqual(sorted(seen), sorted("r%d" % i for i in range(30)))
        # later engine requests are sized down from the observed item size
        asked = [int(x.split(":")[2]) for x in self.api.calls if x.startswith("next_batch:read")]
        self.assertLess(asked[-1], 30)

    def test_single_huge_item_is_cut(self):
        self.api.queue["audit"] = [{"id": "a0", "text": "x" * 60000}]
        c = Client(self)
        c.initialize()
        result, batch = c.call("next_batch", {"queue": "audit"})
        self.assertLessEqual(len(result["content"][0]["text"]), server.BATCH_CHAR_CAP)
        self.assertTrue(batch["items"][0]["truncated"])

    def test_secret_masking(self):
        c = Client(self)
        c.initialize()
        result, st = c.call("status")
        text = result["content"][0]["text"]
        self.assertNotIn(SECRET, text)
        self.assertEqual(st["secrets"][0]["value"], server.mask(SECRET))
        self.assertTrue(st["secrets"][0]["value"].startswith(SECRET[:4]))
        self.assertIn(str(len(SECRET)), st["secrets"][0]["value"])
        result, rep = c.call("report")
        self.assertNotIn(SECRET, result["content"][0]["text"])
        self.assertEqual(rep["rotate"], [{"name": "OPENAI_API_KEY", "where": 2}])

    def test_upload_refused_when_not_verified(self):
        self.api.phase = "applied"
        c = Client(self)
        c.initialize({"elicitation": {"form": {}, "url": {}}})
        result, body = c.call("upload")
        self.assertTrue(result.get("isError"))
        self.assertIn("verified", body)
        self.assertEqual(self.api.uploaded, [])
        self.assertEqual(c.elicitations, [])

    def test_upload_refused_without_elicitation(self):
        self.api.phase = "verified"
        c = Client(self)
        c.initialize({})
        _, body = c.call("upload")
        self.assertFalse(body["uploaded"])
        self.assertIn("python3 -m mt upload", body["reason"])
        self.assertEqual(self.api.uploaded, [])
        self.assertEqual(c.elicitations, [])

    def test_upload_declined(self):
        self.api.phase = "verified"
        c = Client(self)
        c.initialize({"elicitation": {}})
        for answer in ({"action": "decline"}, {"action": "cancel"},
                       {"action": "accept", "content": {"confirm": False}}):
            c.elicit_answer = answer
            _, body = c.call("upload")
            self.assertFalse(body["uploaded"])
        self.assertEqual(self.api.uploaded, [])
        self.assertEqual(len(c.elicitations), 3)

    def test_upload_after_accept(self):
        self.api.phase = "verified"
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "s1.jsonl"), "w") as f:
            f.write("x" * 2048)
        sys.modules["mt.api"] = api = make_fake_api("verified", out)
        c = Client(self)
        c.initialize({"elicitation": {"form": {}, "url": {}}})
        c.elicit_answer = {"action": "accept", "content": {"confirm": True}}
        _, body = c.call("upload", {"url": "https://example.org/donate", "label": "me"})
        self.assertTrue(body["uploaded"])
        self.assertEqual(api.uploaded, [("https://example.org/donate", "me")])
        params = c.elicitations[0]["params"]
        self.assertEqual(params["mode"], "form")
        self.assertIn("https://example.org/donate", params["message"])
        self.assertIn("7 sessions", params["message"])
        self.assertIn("2.0 KB", params["message"])
        self.assertEqual(params["requestedSchema"]["properties"]["confirm"]["type"], "boolean")


class StdioProcessTest(unittest.TestCase):
    """`python3 -m mt.server`-style process: stdout carries only JSON-RPC lines."""

    def test_process_stdout_is_protocol_only(self):
        boot = ("import sys, types; sys.path.insert(0, %r); sys.path.insert(0, %r);"
                "import test_server as t; a = t.make_fake_api(); s = a.status;"
                "a.status = lambda: (print('stray print'), s())[1]; sys.modules['mt.api'] = a;"
                "from mt import server; server.main()"
                % (ROOT, os.path.join(ROOT, "tests")))
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "status", "arguments": {}}},
        ]
        inp = "".join(json.dumps(m) + "\n" for m in msgs)
        p = subprocess.run([sys.executable, "-c", boot], input=inp, capture_output=True,
                           text=True, timeout=30)
        lines = [l for l in p.stdout.splitlines() if l]
        replies = [json.loads(l) for l in lines]
        replies.sort(key=lambda r: r["id"])
        self.assertEqual([r["id"] for r in replies], [1, 2, 3], p.stderr)
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertNotIn(SECRET, p.stdout)
        self.assertIn("stray print", p.stderr)


if __name__ == "__main__":
    unittest.main()
