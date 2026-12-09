import hashlib
import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers import all_readers
from mt.readers.base import leaves
from mt.readers.opencode import OpencodeReader


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def _digest(d):
    h = hashlib.sha256()
    for root, dirs, files in sorted(os.walk(d)):
        for f in sorted(files):
            p = os.path.join(root, f)
            h.update(p.encode())
            with open(p, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()


def build_store(home):
    data = os.path.join(home, ".local", "share", "opencode")
    os.makedirs(data)
    db = os.path.join(data, "opencode.db")
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE session (id text PRIMARY KEY, project_id text, title text, time_created integer);
        CREATE TABLE message (id text PRIMARY KEY, session_id text, time_created integer, data text NOT NULL);
        CREATE TABLE part (id text PRIMARY KEY, message_id text, session_id text, time_created integer, data text NOT NULL);
        CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, data text NOT NULL);
        CREATE TABLE session_part (message_id text, session_id text, ordinal integer, type text, call_id text, data text,
                                   PRIMARY KEY (message_id, ordinal));
        CREATE TABLE session_share (session_id text PRIMARY KEY, id text, secret text, url text);
        CREATE TABLE credential (id text PRIMARY KEY, label text, value text);
        CREATE TABLE blob (hash text PRIMARY KEY, mime text, data blob);
    """)
    j = json.dumps
    con.execute("INSERT INTO session VALUES ('ses_1','prj_1','fix login',1)")
    con.execute("INSERT INTO message VALUES ('msg_u','ses_1',1,?)", (j({"id": "msg_u", "role": "user", "sessionID": "ses_1"}),))
    con.execute("INSERT INTO message VALUES ('msg_a','ses_1',2,?)", (j({"id": "msg_a", "role": "assistant", "modelID": "m"}),))
    con.executemany("INSERT INTO part VALUES (?,?,?,?,?)", [
        ("prt_1", "msg_u", "ses_1", 1, j({"type": "text", "text": "hi I am Alice"})),
        ("prt_2", "msg_a", "ses_1", 2, j({"type": "reasoning", "text": "user wants login"})),
        ("prt_3", "msg_a", "ses_1", 3, j({"type": "text", "text": "Sure, Alice."})),
        ("prt_4", "msg_a", "ses_1", 4, j({"type": "tool", "tool": "bash", "callID": "c1",
                                          "state": {"status": "completed", "input": {"command": "ls /home/alice"},
                                                    "output": "notes.txt", "title": "ls", "metadata": {}}})),
        ("prt_5", "msg_u", "ses_1", 5, j({"type": "text", "text": "injected", "synthetic": True})),
    ])
    con.execute("INSERT INTO session_message VALUES ('m2u','ses_1','user',?)", (j({"text": "v2 prompt", "files": []}),))
    con.execute("INSERT INTO session_message VALUES ('m2a','ses_1','assistant',?)", (j({
        "content": [{"type": "text", "text": "v2 answer"}, {"type": "reasoning", "text": "v2 think"},
                    {"type": "tool", "id": "t", "name": "read",
                     "state": {"status": "completed", "input": {"path": "a.py"}, "content": [{"type": "text", "text": "v2 out"}]}}]}),))
    con.execute("INSERT INTO session_part VALUES ('m2a','ses_1',0,'text',NULL,?)", (j({"text": "v2 part text"}),))
    con.execute("INSERT INTO session_share VALUES ('ses_1','sh','topsecret','https://x')")
    con.execute("INSERT INTO credential VALUES ('c','openai','sk-SECRET')")
    con.execute("INSERT INTO blob VALUES ('h','image/png',?)", (b"\x89PNG" * 10,))
    con.commit()
    con.close()   # WAL is checkpointed on close; leave a -wal anyway via a second, open writer below
    keep = sqlite3.connect(db)
    keep.execute("PRAGMA wal_autocheckpoint=0")
    keep.execute("INSERT INTO session VALUES ('ses_2','prj_1','from wal',3)")
    keep.commit()

    st = os.path.join(data, "storage")
    _write(os.path.join(st, "session", "prj_1", "ses_old.json"), {"id": "ses_old", "title": "old one"})
    _write(os.path.join(st, "message", "ses_old", "msg_ou.json"), {"id": "msg_ou", "sessionID": "ses_old", "role": "user"})
    _write(os.path.join(st, "message", "ses_old", "msg_oa.json"), {"id": "msg_oa", "sessionID": "ses_old", "role": "assistant"})
    _write(os.path.join(st, "part", "msg_ou", "prt_a.json"),
           {"id": "prt_a", "messageID": "msg_ou", "sessionID": "ses_old", "type": "text", "text": "old human"})
    _write(os.path.join(st, "part", "msg_oa", "prt_b.json"),
           {"id": "prt_b", "messageID": "msg_oa", "sessionID": "ses_old", "type": "tool", "tool": "read",
            "state": {"status": "error", "input": {"filePath": "/x"}, "error": "nope"}})
    return data, keep


class OpencodeReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.data, self.keep = build_store(self.home)
        self.reader = OpencodeReader(self.home)

    def tearDown(self):
        self.keep.close()
        self.tmp.cleanup()

    def kinds(self, rec):
        out = {}
        for k, s in self.reader.texts(self.reader.structural(rec)):
            out.setdefault(s, set()).add(k)
        return out

    def test_discovered(self):
        self.assertIn("opencode", [r.name for r in all_readers(self.home)])

    def test_sources(self):
        rels = [s.rel for s in self.reader.sources()]
        self.assertEqual(rels[0], "opencode.db")
        self.assertIn("storage/part/msg_ou/prt_a.json", rels)
        self.assertIn("storage/session/prj_1/ses_old.json", rels)
        self.assertTrue(all(s.agent == "opencode" for s in self.reader.sources()))

    def test_not_installed(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(OpencodeReader(empty).sources()), [])

    def db_records(self):
        src = next(s for s in self.reader.sources() if s.rel == "opencode.db")
        return list(self.reader.records(src))

    def test_db_records_and_readonly(self):
        before = _digest(self.data)
        recs = self.db_records()
        self.assertEqual(_digest(self.data), before)
        tables = {r["table"] for r in recs}
        self.assertNotIn("credential", tables)
        self.assertIn("ses_2", [r["row"]["id"] for r in recs if r["table"] == "session"])   # read through the WAL
        part = next(r for r in recs if r["table"] == "part" and r["row"]["id"] == "prt_1")
        self.assertEqual(part["row"]["data"]["text"], "hi I am Alice")      # JSON column parsed
        self.assertEqual(part["role"], "user")
        blob = next(r for r in recs if r["table"] == "blob")
        self.assertTrue(blob["row"]["data"].startswith("[removed: 40 bytes"))
        share = next(r for r in recs if r["table"] == "session_share")
        self.assertEqual(self.reader.structural(share)["row"]["secret"], "")
        json.dumps(recs)

    def test_db_kinds(self):
        k = {}
        for rec in self.db_records():
            for s, ks in self.kinds(rec).items():
                k.setdefault(s, set()).update(ks)
        self.assertEqual(k["hi I am Alice"], {"human"})
        self.assertEqual(k["Sure, Alice."], {"assistant"})
        self.assertEqual(k["user wants login"], {"thinking"})
        self.assertEqual(k["ls /home/alice"], {"tool_input"})
        self.assertEqual(k["notes.txt"], {"tool_result"})
        self.assertEqual(k["injected"], {"other"})
        self.assertEqual(k["v2 prompt"], {"human"})
        self.assertEqual(k["v2 answer"], {"assistant"})
        self.assertEqual(k["v2 think"], {"thinking"})
        self.assertEqual(k["a.py"], {"tool_input"})
        self.assertEqual(k["v2 out"], {"tool_result"})
        self.assertEqual(k["v2 part text"], {"assistant"})
        self.assertEqual(k["fix login"], {"other"})

    def test_every_string_reported(self):
        for src in self.reader.sources():
            for rec in self.reader.records(src):
                rec = self.reader.structural(rec)
                self.assertEqual(sorted(leaves(rec)), sorted(s for _, s in self.reader.texts(rec)))

    def test_json_store(self):
        srcs = {s.rel: s for s in self.reader.sources()}
        rec = next(self.reader.records(srcs["storage/part/msg_ou/prt_a.json"]))
        self.assertEqual(rec["text"], "old human")
        self.assertEqual(self.kinds(rec)["old human"], {"human"})
        k = self.kinds(next(self.reader.records(srcs["storage/part/msg_oa/prt_b.json"])))
        self.assertEqual(k["/x"], {"tool_input"})
        self.assertEqual(k["nope"], {"tool_result"})


if __name__ == "__main__":
    unittest.main()
