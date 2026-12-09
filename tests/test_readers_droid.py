import json
import os
import tempfile
import unittest

from mt.readers.droid import DroidReader

LINES = [
    {"type": "session_start", "sessionId": "u1", "title": "Fix login", "owner": "o", "cwd": "/w/proj"},
    {"type": "message", "id": "m1", "timestamp": "t", "message": {
        "role": "user", "content": [{"type": "text", "text": "ask Carol about the bug"}]}},
    {"type": "message", "id": "m2", "timestamp": "t", "parentId": "m1", "message": {
        "role": "assistant", "content": [
            {"type": "thinking", "thinking": "plan it", "signature": "SIG"},
            {"type": "text", "text": "Reading the file"},
            {"type": "tool_use", "id": "c1", "name": "Read", "input": {"file_path": "/w/proj/a.py"}}]}},
    {"type": "message", "id": "m3", "timestamp": "t", "parentId": "m2", "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c1", "content": [{"type": "text", "text": "print(1)"}]}]}},
    {"type": "message", "id": "m4", "timestamp": "t", "message": {"role": "user", "content": "plain string"}},
    {"type": "compaction_state", "id": "k1", "timestamp": "t", "summaryText": "summary so far",
     "summaryTokens": 3, "removedCount": 2},
    {"type": "todo_state", "id": "td", "timestamp": "t", "todos": "1. x", "messageIndex": 1},
]


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class DroidReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        s = os.path.join(self.home, ".factory", "sessions")
        jl = "\n".join(json.dumps(x) for x in LINES) + "\n\n"
        _write(os.path.join(s, "-w-proj", "u1.jsonl"), jl)
        _write(os.path.join(s, "-w-proj", "u1.settings.json"), "{}")
        _write(os.path.join(s, "u0.jsonl"), jl)
        _write(os.path.join(s, "btw", "u2.jsonl"), jl)
        _write(os.path.join(s, ".favorites"), "[]")
        _write(os.path.join(self.home, ".factory", "settings.json"), "{}")
        self.reader = DroidReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        srcs = list(self.reader.sources())
        self.assertEqual(sorted(s.rel for s in srcs), [
            ".factory/sessions/-w-proj/u1.jsonl",
            ".factory/sessions/btw/u2.jsonl",
            ".factory/sessions/u0.jsonl",
        ])
        self.assertTrue(all(s.agent == "droid" and os.path.isfile(s.path) for s in srcs))

    def test_records(self):
        src = next(s for s in self.reader.sources() if s.rel.endswith("u1.jsonl"))
        recs = list(self.reader.records(src))
        self.assertEqual([r["type"] for r in recs], [x["type"] for x in LINES])

    def test_texts(self):
        k = {}
        for rec in LINES:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["plain string"], {"human"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k["/w/proj/a.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["/w/proj"], {"other"})
        self.assertEqual(k["file_path"], {"other"})
        self.assertNotIn("SIG", k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(DroidReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".factory"))
            self.assertEqual(list(DroidReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import droid
        self.assertIs(droid.READER, DroidReader)


if __name__ == "__main__":
    unittest.main()
