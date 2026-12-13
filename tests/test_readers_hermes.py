import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers.hermes import HermesReader


def _db(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT, cwd TEXT, started_at REAL NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT, tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL NOT NULL, reasoning TEXT);
        CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, prompt TEXT NOT NULL);
        CREATE TABLE gateway_routing (k TEXT, v TEXT);
    """)
    con.execute("INSERT INTO sessions VALUES ('s1','cli','Fix login','/w/proj',1)")
    con.execute("INSERT INTO sessions VALUES ('s2','telegram','Family chat',NULL,2)")
    calls = json.dumps([{"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{\"command\": \"ls /w/proj\"}"}}])
    rows = [("s1", "user", "ask Carol about the bug", None, None, None, None),
            ("s1", "assistant", "Reading the file", None, calls, None, "plan it"),
            ("s1", "tool", "a.py b.py", "c1", None, "terminal", None),
            ("s2", "user", "dinner at eight, Mehmet", None, None, None, None)]
    con.executemany("INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, tool_name, timestamp, reasoning) VALUES (?,?,?,?,?,?,0,?)",
                    [(s, r, c, tc, tcs, tn, re) for s, r, c, tc, tcs, tn, re in rows])
    con.execute("INSERT INTO gateway_routing VALUES ('token','SECRET')")
    con.commit()
    con.close()


class HermesReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        _db(os.path.join(self.home, ".hermes", "state.db"))
        _db(os.path.join(self.home, ".hermes", "profiles", "work", "state.db"))
        self.r = HermesReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources_are_the_default_home_and_every_profile(self):
        self.assertEqual([s.rel for s in self.r.sources()], [".hermes/state.db", ".hermes/profiles/work/state.db"])

    def test_messaging_sessions_and_other_tables_are_left_out(self):
        recs = list(self.r.records(next(self.r.sources())))
        dump = json.dumps(recs)
        self.assertNotIn("Mehmet", dump)
        self.assertNotIn("Family chat", dump)
        self.assertNotIn("SECRET", dump)
        self.assertEqual([r["row"]["id"] for r in recs if r["table"] == "sessions"], ["s1"])
        self.assertEqual(len([r for r in recs if r["table"] == "messages"]), 3)

    def test_kinds(self):
        got = set()
        for rec in self.r.records(next(self.r.sources())):
            got.update(self.r.texts(self.r.structural(rec)))
        self.assertIn(("human", "ask Carol about the bug"), got)
        self.assertIn(("assistant", "Reading the file"), got)
        self.assertIn(("thinking", "plan it"), got)
        self.assertIn(("tool_result", "a.py b.py"), got)
        self.assertIn(("tool_input", "{\"command\": \"ls /w/proj\"}"), got)
        self.assertIn(("other", "Fix login"), got)


if __name__ == "__main__":
    unittest.main()
