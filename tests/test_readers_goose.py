import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers.goose import GooseReader

USER = {"id": "m1", "role": "user", "created": 1, "metadata": {},
        "content": [{"type": "text", "text": "ask Carol about the bug"}]}
ASSISTANT = {"id": "m2", "role": "assistant", "created": 2, "metadata": {}, "content": [
    {"type": "thinking", "thinking": "plan it", "signature": "SIG"},
    {"type": "text", "text": "Reading the file"},
    {"type": "toolRequest", "id": "c1", "toolCall": {"status": "success", "value": {
        "name": "developer__shell", "arguments": {"command": "cat /w/proj/a.py"}}}}]}
RESULT = {"id": "m3", "role": "user", "created": 3, "metadata": {}, "content": [
    {"type": "toolResponse", "id": "c1", "toolResult": {"status": "success", "value": {
        "content": [{"type": "text", "text": "print(1)"}]}}}]}
META = {"description": "Fix login", "working_dir": "/w/proj"}


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class GooseReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        s = os.path.join(self.home, ".local", "share", "goose", "sessions")
        _write(os.path.join(s, "20250101_120000.jsonl"),
               "\n".join(json.dumps(x) for x in (META, USER, ASSISTANT, RESULT)) + "\n")
        con = sqlite3.connect(os.path.join(s, "sessions.db"))
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, description TEXT, working_dir TEXT)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, "
                    "content_json TEXT, created_timestamp INTEGER, metadata_json TEXT)")
        con.execute("INSERT INTO sessions VALUES ('s1', 'Fix login', '/w/proj')")
        for i, m in enumerate((USER, ASSISTANT, RESULT)):
            con.execute("INSERT INTO messages VALUES (?, 's1', ?, ?, ?, '{}')",
                        (i, m["role"], json.dumps(m["content"]), i))
        con.commit()
        con.close()
        win = os.path.join(self.home, "AppData", "Roaming", "Block", "goose", "data", "sessions")
        _write(os.path.join(win, "w.jsonl"), json.dumps(META) + "\n")
        _write(os.path.join(self.home, ".config", "goose", "config.yaml"), "x: 1")
        self.reader = GooseReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        self.assertEqual(sorted(s.rel for s in self.reader.sources()), [
            ".local/share/goose/sessions/20250101_120000.jsonl",
            ".local/share/goose/sessions/sessions.db",
            "AppData/Roaming/Block/goose/data/sessions/w.jsonl",
        ])

    def _kinds(self, recs):
        k = {}
        for rec in recs:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        return k

    def _check(self, k):
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k["cat /w/proj/a.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertEqual(k["command"], {"other"})
        self.assertNotIn("SIG", k)

    def test_jsonl(self):
        src = next(s for s in self.reader.sources() if s.rel.endswith("120000.jsonl"))
        recs = list(self.reader.records(src))
        self.assertEqual(len(recs), 4)
        self.assertIn("_session", recs[0])
        self._check(self._kinds(recs))

    def test_db(self):
        src = next(s for s in self.reader.sources() if s.rel.endswith(".db"))
        recs = list(self.reader.records(src))
        self.assertEqual([r["table"] for r in recs], ["sessions"] + ["messages"] * 3)
        self._check(self._kinds(recs))

    def test_corrupt_db(self):
        p = os.path.join(self.home, ".local", "share", "goose", "sessions", "sessions.db")
        _write(p, "not a database")
        src = next(s for s in self.reader.sources() if s.rel.endswith(".db"))
        recs = list(self.reader.records(src))
        self.assertTrue(all("_error" in r for r in recs) and recs)

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(GooseReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import goose
        self.assertIs(goose.READER, GooseReader)


if __name__ == "__main__":
    unittest.main()
