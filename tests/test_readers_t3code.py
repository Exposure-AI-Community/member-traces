import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from mt.readers.base import leaves
from mt.readers.t3code import T3CodeReader


def make_v2(path):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE auth_sessions (session_id TEXT, token TEXT)")
    con.execute("INSERT INTO auth_sessions VALUES ('s', 'SECRET')")
    con.execute("""CREATE TABLE orchestration_v2_projection_messages (
        message_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, node_id TEXT, role TEXT,
        streaming INTEGER, created_at TEXT, updated_at TEXT, payload_json TEXT, search_text TEXT)""")
    con.execute("""CREATE TABLE orchestration_v2_projection_turn_items (
        turn_item_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, node_id TEXT,
        provider_thread_id TEXT, provider_turn_id TEXT, parent_item_id TEXT, ordinal INTEGER,
        type TEXT, status TEXT, updated_at TEXT, payload_json TEXT)""")
    msgs = [("m1", "user", "fix the login bug"), ("m2", "assistant", "Done, patched auth.ts")]
    for mid, role, text in msgs:
        con.execute("INSERT INTO orchestration_v2_projection_messages VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (mid, "t1", None, None, role, 0, "x", "x",
                     json.dumps({"id": mid, "role": role, "text": text, "attachments": []}), text))
    items = [
        ("i1", "reasoning", {"type": "reasoning", "text": "think hard", "streaming": False}),
        ("i2", "command_execution", {"type": "command_execution", "input": "ls -la",
                                     "output": "total 0", "exitCode": 0}),
        ("i3", "dynamic_tool", {"type": "dynamic_tool", "toolName": "Read",
                                "input": {"file_path": "/a"}, "output": {"content": "abc"}}),
    ]
    for n, (iid, typ, p) in enumerate(items):
        con.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (iid, "t1", None, None, None, None, None, n, typ, "completed", "x", json.dumps(p)))
    con.commit()
    return con  # left open so the WAL holds the rows


class T3CodeReaderTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        d = os.path.join(self.home, ".t3", "userdata")
        os.makedirs(d)
        self.db = os.path.join(d, "statev2.sqlite")
        self.con = make_v2(self.db)

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.home)

    def test_missing_install(self):
        empty = tempfile.mkdtemp()
        try:
            self.assertEqual(list(T3CodeReader(empty).sources()), [])
        finally:
            os.rmdir(empty)

    def test_sources_only_conversation_tables(self):
        rels = sorted(s.rel for s in T3CodeReader(self.home).sources())
        self.assertEqual(rels, [
            "userdata/statev2.sqlite/orchestration_v2_projection_messages.jsonl",
            "userdata/statev2.sqlite/orchestration_v2_projection_turn_items.jsonl",
        ])

    def test_records_and_kinds(self):
        r = T3CodeReader(self.home)
        before = sorted(os.listdir(os.path.dirname(self.db)))
        out = {}
        for s in r.sources():
            out[s.rel.rsplit("/", 1)[-1]] = list(r.records(s))
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.db))), before)  # read-only
        msgs = out["orchestration_v2_projection_messages.jsonl"]
        self.assertEqual(len(msgs), 2)  # rows still in the WAL were read via the copied -wal
        self.assertEqual(msgs[0]["payload_json"]["text"], "fix the login bug")

        kinds = {}
        for rec in msgs + out["orchestration_v2_projection_turn_items.jsonl"]:
            pairs = list(r.texts(rec))
            self.assertEqual(sorted(t for _, t in pairs), sorted(leaves(rec)))
            for k, t in pairs:
                kinds.setdefault(t, set()).add(k)
        self.assertEqual(kinds["fix the login bug"], {"human"})
        self.assertEqual(kinds["Done, patched auth.ts"], {"assistant"})
        self.assertEqual(kinds["think hard"], {"thinking"})
        self.assertEqual(kinds["ls -la"], {"tool_input"})
        self.assertEqual(kinds["total 0"], {"tool_result"})
        self.assertEqual(kinds["/a"], {"tool_input"})
        self.assertEqual(kinds["abc"], {"tool_result"})


if __name__ == "__main__":
    unittest.main()
