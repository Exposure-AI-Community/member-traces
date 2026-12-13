import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from mt.readers.crush import CrushReader

PARTS_USER = [{"type": "text", "data": {"text": "ask Carol about the bug", "context": "<host>x</host>"}}]
PARTS_HIDDEN = [{"type": "text", "data": {"text": "continue", "hidden": True}}]
PARTS_ASSISTANT = [
    {"type": "reasoning", "data": {"thinking": "plan it", "signature": "SIG", "thought_signature": "TSIG"}},
    {"type": "text", "data": {"text": "Reading the file"}},
    {"type": "tool_call", "data": {"id": "c1", "name": "view", "input": "{\"file_path\":\"/w/proj/a.py\"}",
                                   "finished": True}},
    {"type": "finish", "data": {"reason": "tool_use", "time": 1}},
]
PARTS_TOOL = [{"type": "tool_result", "data": {"tool_call_id": "c1", "name": "view", "content": "print(1)",
                                               "metadata": "{\"lines\":1}", "is_error": False}}]
PARTS_SHELL = [{"type": "shell_command", "data": {"command": "ls ~/carol", "output": "notes.txt", "exit_code": 0}}]
PARTS_IMAGE = [{"type": "binary", "data": {"Path": "/w/shot.png", "MIMEType": "image/png", "Data": "QUJD" * 300}}]


def _build(path):
    con = sqlite3.connect(path)
    con.execute("PRAGMA synchronous=OFF")
    con.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, title TEXT, todos TEXT);
        CREATE TABLE messages (id TEXT PRIMARY KEY, session_id TEXT, role TEXT, parts TEXT, model TEXT);
        CREATE TABLE files (id TEXT, session_id TEXT, path TEXT, content TEXT, version INTEGER);
        CREATE TABLE compaction_ledger (id TEXT, session_id TEXT, seq INTEGER, kind TEXT, text TEXT);
    """)
    con.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("s1", None, "Fix login", json.dumps(
        [{"content": "write tests", "status": "pending", "active_form": "Writing tests"}])))
    for i, (role, parts) in enumerate([("user", PARTS_USER), ("user", PARTS_HIDDEN), ("assistant", PARTS_ASSISTANT),
                                       ("tool", PARTS_TOOL), ("user", PARTS_SHELL), ("user", PARTS_IMAGE)]):
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?)", ("m%d" % i, "s1", role, json.dumps(parts), "m"))
    con.execute("INSERT INTO files VALUES ('f1','s1','/w/proj/a.py','secret_code()',0)")
    con.execute("INSERT INTO compaction_ledger VALUES ('l1','s1',0,'decision','use sqlite')")
    con.commit()
    con.close()


_TEMPLATE = []


def _make_db(path):
    if not _TEMPLATE:
        fd, tpl = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(tpl)
        _build(tpl)
        _TEMPLATE.append(tpl)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    shutil.copyfile(_TEMPLATE[0], path)


class CrushReaderTest(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        while _TEMPLATE:
            os.unlink(_TEMPLATE.pop())

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        h = self.home
        _make_db(os.path.join(h, "code", "proj", ".crush", "crush.db"))                  # found by walk
        _make_db(os.path.join(h, "a", "b", "c", "d", "e", "deep", ".crush", "crush.db"))  # depth 6: found
        _make_db(os.path.join(h, "a", "b", "c", "d", "e", "f", "g", ".crush", "crush.db"))  # too deep, unlisted
        _make_db(os.path.join(h, "code", "node_modules", "x", ".crush", "crush.db"))     # skipped
        _make_db(os.path.join(h, ".cache", "x", ".crush", "crush.db"))                   # other dot-dir: skipped
        _make_db(os.path.join(h, ".local", "share", "crush", ".crush", "crush.db"))      # crush server workspace
        outside = os.path.join(self.tmp.name, "elsewhere", "data")
        _make_db(os.path.join(outside, "crush.db"))                                      # custom data_directory
        g = os.path.join(h, ".local", "share", "crush")
        with open(os.path.join(g, "projects.json"), "w") as fh:
            json.dump({"projects": [
                {"path": "/x/other", "data_dir": outside, "last_accessed": "t"},
                {"path": os.path.join(h, "code", "proj"), "data_dir": os.path.join(h, "code", "proj", ".crush")},
                {"path": "/gone", "data_dir": "/gone/.crush"},
            ]}, fh)
        with open(os.path.join(g, "crush.json"), "w") as fh:
            fh.write('{"providers": {"x": {"api_key": "KEY"}}}')
        self.reader = CrushReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        rels = sorted(s.rel for s in self.reader.sources())
        self.assertEqual(rels, sorted([
            ".local/share/crush/.crush/crush.db",
            "_outside_home/" + os.path.join(self.tmp.name, "elsewhere", "data", "crush.db").lstrip("/"),
            "a/b/c/d/e/deep/.crush/crush.db",
            "code/proj/.crush/crush.db",
        ]))
        self.assertTrue(all(s.agent == "crush" and os.path.isfile(s.path) for s in self.reader.sources()))

    def test_records(self):
        src = next(s for s in self.reader.sources() if s.rel == "code/proj/.crush/crush.db")
        recs = list(self.reader.records(src))
        tables = [r["table"] for r in recs]
        self.assertEqual(tables.count("messages"), 6)
        self.assertIn("sessions", tables)
        msg = next(r for r in recs if r["table"] == "messages")
        self.assertIsInstance(msg["row"]["parts"], list)

    def test_texts(self):
        src = next(s for s in self.reader.sources() if s.rel == "code/proj/.crush/crush.db")
        k = {}
        for rec in self.reader.records(src):
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["continue"], {"other"})
        self.assertEqual(k["<host>x</host>"], {"other"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k['{"file_path":"/w/proj/a.py"}'], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k['{"lines":1}'], {"tool_result"})
        self.assertEqual(k["ls ~/carol"], {"human"})
        self.assertEqual(k["notes.txt"], {"tool_result"})
        self.assertEqual(k["secret_code()"], {"tool_result"})
        self.assertEqual(k["use sqlite"], {"assistant"})
        self.assertEqual(k["write tests"], {"assistant"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertEqual(k["/w/proj/a.py"], {"other"})
        self.assertIn("thinking", k)          # keys are yielded too
        self.assertNotIn("SIG", k)
        self.assertNotIn("TSIG", k)
        self.assertNotIn("QUJD" * 300, k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_corrupt_db(self):
        bad = os.path.join(self.home, "code", "bad", ".crush", "crush.db")
        os.makedirs(os.path.dirname(bad))
        with open(bad, "wb") as fh:
            fh.write(b"not a database" * 100)
        src = next(s for s in self.reader.sources() if s.rel == "code/bad/.crush/crush.db")
        recs = list(self.reader.records(src))
        self.assertTrue(all(r["table"] == "_error" for r in recs))

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(CrushReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import crush
        self.assertIs(crush.READER, CrushReader)


if __name__ == "__main__":
    unittest.main()
