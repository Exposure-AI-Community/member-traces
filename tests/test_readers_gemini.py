import json
import os
import tempfile
import unittest
from collections import Counter

from mt.readers.base import leaves
from mt.readers.gemini import GeminiCliReader

USER = {"id": "m1", "timestamp": "t", "type": "user", "content": [{"text": "I am Alice"}]}
GEMINI = {"id": "m2", "timestamp": "t", "type": "gemini", "content": [{"text": "Hi Alice"}],
          "thoughts": [{"subject": "Greeting", "description": "greet Alice", "timestamp": "t"}],
          "toolCalls": [{"id": "c1", "name": "read_file", "args": {"path": "/home/alice/a.txt"},
                         "result": [{"functionResponse": {"name": "read_file",
                                                          "response": {"output": "secret file"}}}],
                         "status": "success", "timestamp": "t"}],
          "model": "gemini-3"}


class GeminiReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        proj = os.path.join(self.home, ".gemini", "tmp", "abc123")
        os.makedirs(os.path.join(proj, "chats", "parent-sess"))
        with open(os.path.join(proj, "chats", "session-2026-11-01T10-00-aaaa.jsonl"), "w") as fh:
            fh.write(json.dumps({"sessionId": "s", "projectHash": "abc123", "startTime": "t"}) + "\n")
            fh.write(json.dumps(USER) + "\n")
            fh.write(json.dumps(GEMINI) + "\n")
            fh.write(json.dumps({"$set": {"summary": "Alice chat"}}) + "\n")
            fh.write(json.dumps({"$rewindTo": "m2"}) + "\n")
        with open(os.path.join(proj, "chats", "parent-sess", "sub.jsonl"), "w") as fh:
            fh.write(json.dumps(USER) + "\n")
        with open(os.path.join(proj, "chats", "session-old.json"), "w") as fh:
            json.dump({"sessionId": "s0", "projectHash": "abc123", "messages": [USER, GEMINI]}, fh)
        with open(os.path.join(proj, "logs.json"), "w") as fh:
            json.dump([{"sessionId": "s", "messageId": 0, "type": "user", "message": "typed by Alice",
                        "timestamp": "t"}], fh)
        with open(os.path.join(proj, "checkpoint-mytag.json"), "w") as fh:
            json.dump([{"role": "user", "parts": [{"text": "saved ask"}]},
                       {"role": "model", "parts": [{"text": "musing", "thought": True},
                                                   {"functionCall": {"name": "ls", "args": {"dir": "/x"}}}]}], fh)
        os.makedirs(os.path.join(self.home, ".gemini", "tmp", "bin"))
        self.r = GeminiCliReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        self.assertEqual(sorted(s.rel for s in self.r.sources()), [
            "tmp/abc123/chats/parent-sess/sub.jsonl",
            "tmp/abc123/chats/session-2026-11-01T10-00-aaaa.jsonl",
            "tmp/abc123/chats/session-old.json",
            "tmp/abc123/checkpoint-mytag.json",
            "tmp/abc123/logs.json"])

    def test_missing(self):
        self.assertEqual(list(GeminiCliReader(os.path.join(self.home, "none")).sources()), [])

    def test_kinds(self):
        kinds = {}
        n = 0
        for s in self.r.sources():
            for rec in self.r.records(s):
                n += 1
                rec = self.r.structural(rec)
                t = list(self.r.texts(rec))
                self.assertEqual(Counter(leaves(rec)), Counter(x for _, x in t), rec)
                for k, x in t:
                    kinds.setdefault(x, set()).add(k)
        self.assertEqual(n, 5 + 1 + 3 + 1 + 2)
        self.assertEqual(kinds["I am Alice"], {"human"})
        self.assertEqual(kinds["Hi Alice"], {"assistant"})
        self.assertEqual(kinds["greet Alice"], {"thinking"})
        self.assertEqual(kinds["/home/alice/a.txt"], {"tool_input"})
        self.assertEqual(kinds["secret file"], {"tool_result"})
        self.assertEqual(kinds["typed by Alice"], {"human"})
        self.assertEqual(kinds["saved ask"], {"human"})
        self.assertEqual(kinds["musing"], {"thinking"})
        self.assertEqual(kinds["/x"], {"tool_input"})
        self.assertEqual(kinds["Alice chat"], {"other"})


if __name__ == "__main__":
    unittest.main()
