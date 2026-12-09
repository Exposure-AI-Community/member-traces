import json
import os
import tempfile
import unittest

from mt.readers.copilot_cli import CopilotCliReader

EVENTS = [
    {"type": "session.start", "id": "e1", "timestamp": "2026-01-01T00:00:00Z", "parentId": None,
     "data": {"sessionId": "s1", "context": {"cwd": "/w/proj"}}},
    {"type": "user.message", "id": "e2", "timestamp": "t", "parentId": "e1",
     "data": {"content": "fix the bug Alice found", "transformedContent": "<ctx>fix the bug Alice found",
              "attachments": [{"type": "file", "path": "/w/proj/a.py"}]}},
    {"type": "assistant.reasoning", "id": "e3", "timestamp": "t", "parentId": "e2",
     "data": {"reasoningId": "r1", "content": "think about it"}},
    {"type": "assistant.message", "id": "e4", "timestamp": "t", "parentId": "e3",
     "data": {"messageId": "m1", "content": "I will read the file",
              "encryptedContent": "OPAQUEBLOB", "reasoningOpaque": "OPAQUE2",
              "toolRequests": [{"toolCallId": "c1", "name": "view", "arguments": {"path": "/w/proj/a.py"}}]}},
    {"type": "tool.execution_start", "id": "e5", "timestamp": "t", "parentId": "e4",
     "data": {"toolCallId": "c1", "toolName": "view", "arguments": {"path": "/w/proj/a.py"}}},
    {"type": "tool.execution_complete", "id": "e6", "timestamp": "t", "parentId": "e5",
     "data": {"toolCallId": "c1", "success": True, "result": {"content": "print('hi')"}}},
]

LEGACY = {
    "sessionId": "old1", "startTime": "2025-09-01T00:00:00Z", "selectedModel": "m",
    "chatMessages": [
        {"role": "system", "content": "sys prompt"},
        {"role": "user", "content": "hello from Bob"},
        {"role": "assistant", "content": "hi",
         "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\": \"ls\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "a.py"},
    ],
    "timeline": [
        {"type": "user", "id": "t1", "timestamp": "t", "text": "hello from Bob"},
        {"type": "copilot", "id": "t2", "timestamp": "t", "text": "hi"},
        {"type": "tool_call_completed", "id": "t3", "timestamp": "t", "callId": "c1", "name": "bash",
         "intentionSummary": "list", "arguments": {"command": "ls"}, "result": {"type": "success", "log": "a.py"}},
        {"type": "info", "id": "t4", "timestamp": "t", "text": "note"},
    ],
}


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class CopilotCliReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        base = os.path.join(self.home, ".copilot")
        jl = "\n".join(json.dumps(e) for e in EVENTS) + "\n"
        _write(os.path.join(base, "session-state", "sid-1", "events.jsonl"), jl)
        _write(os.path.join(base, "session-state", "sid-1", "workspace.yaml"), "cwd: /w\n")
        _write(os.path.join(base, "session-state", "sid-1", "plan.md"), "# plan\n")
        _write(os.path.join(base, "session-state", "sid-0.jsonl"), jl)
        _write(os.path.join(base, "history-session-state", "session_old1_1756684800000.json"), json.dumps(LEGACY))
        _write(os.path.join(base, "config.json"), "{}")
        self.reader = CopilotCliReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        rels = sorted(s.rel for s in self.reader.sources())
        self.assertEqual(rels, [
            ".copilot/history-session-state/session_old1_1756684800000.json",
            ".copilot/session-state/sid-0.jsonl",
            ".copilot/session-state/sid-1/events.jsonl",
        ])
        for s in self.reader.sources():
            self.assertEqual(s.agent, "copilot-cli")
            self.assertTrue(os.path.isfile(s.path))

    def test_records(self):
        srcs = {s.rel: s for s in self.reader.sources()}
        recs = list(self.reader.records(srcs[".copilot/session-state/sid-1/events.jsonl"]))
        self.assertEqual([r["type"] for r in recs], [e["type"] for e in EVENTS])
        legacy = list(self.reader.records(srcs[".copilot/history-session-state/session_old1_1756684800000.json"]))
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]["sessionId"], "old1")

    def _kinds(self, rec):
        out = {}
        for kind, text in self.reader.texts(self.reader.structural(rec)):
            out.setdefault(text, set()).add(kind)
        return out

    def test_texts_events(self):
        k = {}
        for e in EVENTS:
            for t, kinds in self._kinds(e).items():
                k.setdefault(t, set()).update(kinds)
        self.assertEqual(k["fix the bug Alice found"], {"human"})
        self.assertEqual(k["<ctx>fix the bug Alice found"], {"human"})
        self.assertEqual(k["think about it"], {"thinking"})
        self.assertEqual(k["I will read the file"], {"assistant"})
        self.assertIn("tool_input", k["/w/proj/a.py"])
        self.assertEqual(k["print('hi')"], {"tool_result"})
        self.assertEqual(k["content"], {"other"})
        self.assertEqual(k["/w/proj"], {"other"})
        self.assertNotIn("OPAQUEBLOB", k)
        self.assertNotIn("OPAQUE2", k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_texts_legacy(self):
        k = self._kinds(LEGACY)
        self.assertEqual(k["hello from Bob"], {"human"})
        self.assertEqual(k["hi"], {"assistant"})
        self.assertEqual(k["sys prompt"], {"other"})
        self.assertEqual(k["a.py"], {"tool_result"})
        self.assertEqual(k['{"command": "ls"}'], {"tool_input"})
        self.assertEqual(k["ls"], {"tool_input"})
        self.assertEqual(k["list"], {"assistant"})
        self.assertEqual(k["note"], {"other"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(CopilotCliReader(empty).sources()), [])
            self.assertEqual(list(CopilotCliReader(os.path.join(empty, "nope")).sources()), [])

    def test_registered(self):
        from mt.readers import copilot_cli
        self.assertIs(copilot_cli.READER, CopilotCliReader)


if __name__ == "__main__":
    unittest.main()
