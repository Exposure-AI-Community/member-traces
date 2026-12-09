import json
import os
import shutil
import tempfile
import unittest

from mt.readers.base import leaves
from mt.readers.pi import PiReader

LINES = [
    {"type": "session", "version": 3, "id": "s1", "timestamp": "t", "cwd": "/home/u/proj"},
    {"type": "model_change", "id": "a", "parentId": None, "timestamp": "t", "provider": "p", "modelId": "m"},
    {"type": "message", "id": "b", "parentId": "a", "timestamp": "t",
     "message": {"role": "user", "content": [{"type": "text", "text": "rename the module"}], "timestamp": 1}},
    {"type": "message", "id": "c", "parentId": "b", "timestamp": "t",
     "message": {"role": "assistant", "content": [
         {"type": "thinking", "thinking": "plan it", "thinkingSignature": "OPAQUEBLOB"},
         {"type": "text", "text": "Renaming now"},
         {"type": "toolCall", "id": "tc1", "name": "bash", "arguments": {"command": "git mv a b"}}],
         "api": "x", "provider": "p", "model": "m", "stopReason": "toolUse", "timestamp": 2}},
    {"type": "message", "id": "d", "parentId": "c", "timestamp": "t",
     "message": {"role": "toolResult", "toolCallId": "tc1", "toolName": "bash",
                 "content": [{"type": "text", "text": "renamed ok"}], "isError": False, "timestamp": 3}},
    {"type": "message", "id": "e", "parentId": "d", "timestamp": "t",
     "message": {"role": "bashExecution", "command": "ls", "output": "a b", "exitCode": 0,
                 "cancelled": False, "truncated": False, "timestamp": 4}},
    {"type": "compaction", "id": "f", "parentId": "e", "timestamp": "t", "summary": "we renamed",
     "firstKeptEntryId": "b", "tokensBefore": 10},
]


class PiReaderTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        d = os.path.join(self.home, ".pi", "agent", "sessions", "--home-u-proj--")
        os.makedirs(d)
        with open(os.path.join(d, "2026-11-24T15-44-26-027Z_s1.jsonl"), "w") as fh:
            for l in LINES:
                fh.write(json.dumps(l) + "\n")

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_missing_install(self):
        empty = tempfile.mkdtemp()
        try:
            self.assertEqual(list(PiReader(empty).sources()), [])
        finally:
            os.rmdir(empty)

    def test_sources(self):
        srcs = list(PiReader(self.home).sources())
        self.assertEqual([s.rel for s in srcs], ["sessions/--home-u-proj--/2026-11-24T15-44-26-027Z_s1.jsonl"])
        self.assertEqual(srcs[0].agent, "pi")

    def test_kinds(self):
        r = PiReader(self.home)
        recs = [r.structural(x) for x in r.records(next(r.sources()))]
        self.assertEqual(len(recs), len(LINES))
        kinds = {}
        for rec in recs:
            pairs = list(r.texts(rec))
            self.assertEqual(sorted(t for _, t in pairs), sorted(leaves(rec)))
            for k, t in pairs:
                kinds.setdefault(t, set()).add(k)
        self.assertNotIn("OPAQUEBLOB", kinds)
        self.assertEqual(kinds["rename the module"], {"human"})
        self.assertEqual(kinds["Renaming now"], {"assistant"})
        self.assertEqual(kinds["plan it"], {"thinking"})
        self.assertEqual(kinds["git mv a b"], {"tool_input"})
        self.assertEqual(kinds["renamed ok"], {"tool_result"})
        self.assertEqual(kinds["ls"], {"tool_input"})
        self.assertEqual(kinds["a b"], {"tool_result"})
        self.assertEqual(kinds["we renamed"], {"assistant"})


if __name__ == "__main__":
    unittest.main()
