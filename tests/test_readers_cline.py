import json
import os
import shutil
import tempfile
import unittest
from collections import Counter

from mt.readers.base import KINDS, leaves
from mt.readers.cline import ClineReader, KiloLegacyReader, RooReader

API = [
    {"role": "user", "content": [
        {"type": "text", "text": "<task>\nFix the login page\n</task>"},
        {"type": "text", "text": "<environment_details>\n# Current Working Directory\n</environment_details>"},
    ]},
    {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "Need to read the file", "signature": "sig"},
        {"type": "text", "text": "I will read the file."},
        {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "src/login.ts"}},
    ]},
    {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "export const x = 1"}]},
        {"type": "text", "text": "[read_file for 'src/login.ts'] Result:\nexport const x = 1"},
    ]},
    {"role": "user", "content": "<feedback>\nuse the other button\n</feedback>"},
    {"type": "reasoning", "summary": [{"type": "summary_text", "text": "planned edit"}], "encrypted_content": "zzz"},
]

UI = [
    {"ts": 1, "type": "say", "say": "task", "text": "Fix the login page"},
    {"ts": 2, "type": "say", "say": "api_req_started", "text": "{\"request\":\"<task>Fix</task>\"}"},
    {"ts": 3, "type": "say", "say": "reasoning", "text": "Need to read the file"},
    {"ts": 4, "type": "say", "say": "text", "text": "I will read the file.", "partial": False},
    {"ts": 5, "type": "ask", "ask": "tool", "text": "{\"tool\":\"readFile\",\"path\":\"src/login.ts\"}"},
    {"ts": 6, "type": "ask", "ask": "command", "text": "npm test"},
    {"ts": 7, "type": "say", "say": "command_output", "text": "1 passed"},
    {"ts": 8, "type": "ask", "ask": "followup", "text": "{\"question\":\"Which button?\"}"},
    {"ts": 9, "type": "say", "say": "user_feedback", "text": "the blue one", "images": []},
    {"ts": 10, "type": "say", "say": "completion_result", "text": "Done."},
]


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


class ClineReaderTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        gs_linux = os.path.join(self.home, ".config", "Code", "User", "globalStorage")
        gs_remote = os.path.join(self.home, ".vscode-server", "data", "User", "globalStorage")
        t = os.path.join(gs_linux, "saoudrizwan.claude-dev", "tasks", "1700000000000")
        _write(os.path.join(t, "api_conversation_history.json"), API)
        _write(os.path.join(t, "ui_messages.json"), UI)
        _write(os.path.join(t, "task_metadata.json"), {"files_in_context": [{"path": "src/login.ts"}]})
        _write(os.path.join(t, "settings.json"), {"apiKey": "secret"})   # never read
        _write(os.path.join(gs_remote, "saoudrizwan.claude-dev", "tasks", "1700000000001",
                            "api_conversation_history.json"), API[:1])
        _write(os.path.join(gs_remote, "rooveterinaryinc.roo-cline", "tasks", "abc-uuid",
                            "ui_messages.json"), UI)
        _write(os.path.join(gs_remote, "rooveterinaryinc.roo-cline", "tasks", "abc-uuid",
                            "history_item.json"), {"id": "abc-uuid", "task": "Fix the login page", "ts": 1})
        sess = os.path.join(self.home, ".cline", "data", "sessions", "s1")
        _write(os.path.join(sess, "s1.messages.json"),
               {"version": 1, "sessionId": "s1", "agent": "lead", "messages": API[:2]})

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_sources_two_hosts(self):
        rels = sorted(s.rel for s in ClineReader(self.home).sources())
        self.assertEqual(rels, [
            "cline-data/sessions/s1/s1.messages.json",
            "code/tasks/1700000000000/api_conversation_history.json",
            "code/tasks/1700000000000/task_metadata.json",
            "code/tasks/1700000000000/ui_messages.json",
            "vscode-server/tasks/1700000000001/api_conversation_history.json",
        ])
        roo = [s.rel for s in RooReader(self.home).sources()]
        self.assertEqual(sorted(roo), ["vscode-server/tasks/abc-uuid/history_item.json",
                                       "vscode-server/tasks/abc-uuid/ui_messages.json"])
        self.assertTrue(all(s.agent == "roo-code" for s in RooReader(self.home).sources()))

    def test_missing_install(self):
        empty = tempfile.mkdtemp()
        try:
            for cls in (ClineReader, RooReader, KiloLegacyReader):
                self.assertEqual(list(cls(empty).sources()), [])
            self.assertEqual(list(KiloLegacyReader(self.home).sources()), [])
        finally:
            shutil.rmtree(empty)

    def _src(self, reader, suffix):
        return next(s for s in reader.sources() if s.rel.endswith(suffix))

    def _kinds(self, reader, src):
        out = []
        for rec in reader.records(src):
            rec = reader.structural(rec)
            got = list(reader.texts(rec))
            self.assertEqual(Counter(t for _, t in got), Counter(leaves(rec)))
            self.assertTrue(all(k in KINDS for k, _ in got))
            out.extend(got)
        return out

    def test_records_and_api_kinds(self):
        r = ClineReader(self.home)
        src = self._src(r, "1700000000000/api_conversation_history.json")
        self.assertEqual(len(list(r.records(src))), len(API))
        got = dict((t, k) for k, t in self._kinds(r, src))
        self.assertEqual(got["<task>\nFix the login page\n</task>"], "human")
        self.assertEqual(got["<feedback>\nuse the other button\n</feedback>"], "human")
        self.assertTrue(got["<environment_details>\n# Current Working Directory\n</environment_details>"]
                        == "tool_result")
        self.assertEqual(got["[read_file for 'src/login.ts'] Result:\nexport const x = 1"], "tool_result")
        self.assertEqual(got["export const x = 1"], "tool_result")
        self.assertEqual(got["Need to read the file"], "thinking")
        self.assertEqual(got["I will read the file."], "assistant")
        self.assertEqual(got["src/login.ts"], "tool_input")
        self.assertEqual(got["planned edit"], "thinking")
        self.assertEqual(got["read_file"], "other")
        self.assertNotIn("sig", got)            # opaque signature emptied by structural()
        self.assertEqual(got["t1"], "other")

    def test_ui_kinds(self):
        r = RooReader(self.home)
        got = dict((t, k) for k, t in self._kinds(r, self._src(r, "ui_messages.json")))
        self.assertEqual(got["Fix the login page"], "human")
        self.assertEqual(got["the blue one"], "human")
        self.assertEqual(got["Need to read the file"], "thinking")
        self.assertEqual(got["I will read the file."], "assistant")
        self.assertEqual(got["Done."], "assistant")
        self.assertEqual(got["npm test"], "tool_input")
        self.assertEqual(got["1 passed"], "tool_result")
        self.assertEqual(got["{\"request\":\"<task>Fix</task>\"}"], "tool_result")
        self.assertEqual(got["{\"question\":\"Which button?\"}"], "assistant")
        hist = dict((t, k) for k, t in self._kinds(r, self._src(r, "history_item.json")))
        self.assertEqual(hist["Fix the login page"], "human")

    def test_sdk_session_and_metadata(self):
        r = ClineReader(self.home)
        recs = list(r.records(self._src(r, "s1.messages.json")))
        self.assertEqual(recs[0], {"version": 1, "sessionId": "s1", "agent": "lead"})
        self.assertEqual(len(recs), 3)
        got = dict((t, k) for k, t in self._kinds(r, self._src(r, "s1.messages.json")))
        self.assertEqual(got["I will read the file."], "assistant")
        self._kinds(r, self._src(r, "task_metadata.json"))

    def test_bad_json(self):
        r = ClineReader(self.home)
        src = self._src(r, "1700000000000/ui_messages.json")
        with open(src.path, "w") as fh:
            fh.write("{not json")
        self.assertEqual(list(r.records(src)), [{"_unparsed": "{not json"}])


if __name__ == "__main__":
    unittest.main()
