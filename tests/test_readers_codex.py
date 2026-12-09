import json
import os
import sqlite3
import tempfile
import unittest
from collections import Counter

from mt.readers.base import leaves
from mt.readers.codex import CodexReader

ROLLOUT = [
    {"timestamp": "t", "type": "session_meta", "payload": {"id": "s1", "cwd": "/home/alice/proj",
                                                           "base_instructions": {"text": "be good"}}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": "<environment_context>cwd</environment_context>"},
                    {"type": "input_text", "text": "hi I am Alice"}]}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "reasoning", "summary": [{"type": "summary_text", "text": "think about Alice"}],
        "encrypted_content": "gAAAA" * 30}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "function_call", "name": "shell", "arguments": "{\"cmd\": \"ls /home/alice\"}", "call_id": "c1"}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "function_call_output", "call_id": "c1", "output": [{"type": "input_text", "text": "notes.txt"}]}},
    {"timestamp": "t", "type": "response_item", "payload": {
        "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Hello Alice"}]}},
    {"timestamp": "t", "type": "event_msg", "payload": {"type": "user_message", "message": "hi I am Alice"}},
    {"timestamp": "t", "type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "CommandExecution", "command": ["ls"], "aggregated_output": "notes.txt", "cwd": "/x"}}},
    {"timestamp": "t", "type": "event_msg", "payload": {"type": "item_completed", "item": {
        "type": "AgentMessage", "content": [{"type": "text", "text": "Done, Alice"}]}}},
    {"timestamp": "t", "type": "compacted", "payload": {"message": "summary", "replacement_history": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "old ask"}]}]}},
]


class CodexReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        root = os.path.join(self.home, ".codex")
        day = os.path.join(root, "sessions", "2026", "11", "15")
        os.makedirs(day)
        with open(os.path.join(day, "rollout-2026-11-15T10-00-00-abc.jsonl"), "w") as fh:
            for r in ROLLOUT:
                fh.write(json.dumps(r) + "\n")
            fh.write("not json\n")
        os.makedirs(os.path.join(root, "archived_sessions"))
        with open(os.path.join(root, "archived_sessions", "rollout-old.jsonl"), "w") as fh:
            fh.write(json.dumps(ROLLOUT[1]) + "\n")
        with open(os.path.join(root, "history.jsonl"), "w") as fh:
            fh.write(json.dumps({"session_id": "s1", "ts": 1, "text": "ask Alice"}) + "\n")
        with open(os.path.join(root, "config.toml"), "w") as fh:
            fh.write("x=1\n")
        self.db = os.path.join(root, "state_5.sqlite")
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE threads (id TEXT, title TEXT, first_user_message TEXT, cwd TEXT)")
        con.execute("INSERT INTO threads VALUES ('s1', 'Alice project', 'hi I am Alice', '/home/alice')")
        con.execute("CREATE TABLE backfill_state (id INTEGER, status TEXT)")
        con.execute("INSERT INTO backfill_state VALUES (1, 'done')")
        con.commit()
        con.close()
        self.r = CodexReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        rels = sorted(s.rel for s in self.r.sources())
        self.assertEqual(rels, ["archived_sessions/rollout-old.jsonl", "history.jsonl",
                                "sessions/2026/11/15/rollout-2026-11-15T10-00-00-abc.jsonl", "state_5.sqlite"])

    def test_missing_store(self):
        self.assertEqual(list(CodexReader(os.path.join(self.home, "nope")).sources()), [])

    def _all(self):
        out = []
        for s in self.r.sources():
            for rec in self.r.records(s):
                rec = self.r.structural(rec)
                t = list(self.r.texts(rec))
                self.assertEqual(Counter(leaves(rec)), Counter(x for _, x in t), rec)
                out.extend(t)
        return out

    def test_kinds(self):
        t = self._all()
        kinds = {}
        for k, x in t:
            kinds.setdefault(x, set()).add(k)
        self.assertEqual(kinds["hi I am Alice"], {"human"})
        self.assertEqual(kinds["<environment_context>cwd</environment_context>"], {"other"})
        self.assertEqual(kinds["rules"], {"other"})
        self.assertEqual(kinds["think about Alice"], {"thinking"})
        self.assertEqual(kinds["{\"cmd\": \"ls /home/alice\"}"], {"tool_input"})
        self.assertEqual(kinds["notes.txt"], {"tool_result"})
        self.assertEqual(kinds["Hello Alice"], {"assistant"})
        self.assertEqual(kinds["Done, Alice"], {"assistant"})
        self.assertEqual(kinds["old ask"], {"human"})
        self.assertEqual(kinds["ask Alice"], {"human"})
        self.assertEqual(kinds["Alice project"], {"other"})
        self.assertIn("not json", kinds)
        self.assertIn("", kinds)  # encrypted_content emptied

    def test_db_only_chat_tables_and_untouched(self):
        with open(self.db, "rb") as fh:
            before = fh.read()
        src = [s for s in self.r.sources() if s.rel == "state_5.sqlite"][0]
        recs = list(self.r.records(src))
        self.assertEqual([r["table"] for r in recs], ["threads"])
        with open(self.db, "rb") as fh:
            self.assertEqual(fh.read(), before)


if __name__ == "__main__":
    unittest.main()
