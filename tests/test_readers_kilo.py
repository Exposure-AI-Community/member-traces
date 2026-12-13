import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from mt.readers import all_readers
from mt.readers.base import leaves
from mt.readers.kilo import KiloCliLegacyReader, KiloReader


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def _db(path, rows):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE session (id text PRIMARY KEY, title text);
        CREATE TABLE message (id text PRIMARY KEY, session_id text, data text NOT NULL);
        CREATE TABLE part (id text PRIMARY KEY, message_id text, session_id text, data text NOT NULL);
        CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, data text NOT NULL);
        CREATE TABLE account (id text PRIMARY KEY, email text, url text, access_token text, refresh_token text);
        CREATE TABLE control_account (email text, url text, access_token text);
        CREATE TABLE credential (id text PRIMARY KEY, connector_id text, value text);
        CREATE TABLE kilo_board (root_session_id text PRIMARY KEY, objective text, objective_message_id text);
        CREATE TABLE kilo_board_message (id text PRIMARY KEY, board_root_session_id text, seq integer,
                                         sender_session_id text, recipient text, type text, body text);
    """)
    for sql, args in rows:
        con.execute(sql, args)
    con.commit()
    con.close()


class KiloReaderTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.data = os.path.join(self.home, ".local", "share", "kilo")
        os.makedirs(self.data)
        j = json.dumps
        _db(os.path.join(self.data, "kilo.db"), [
            ("INSERT INTO session VALUES ('ses_1','fix login')", ()),
            ("INSERT INTO message VALUES ('msg_u','ses_1',?)", (j({"role": "user"}),)),
            ("INSERT INTO message VALUES ('msg_a','ses_1',?)", (j({"role": "assistant"}),)),
            ("INSERT INTO part VALUES ('p1','msg_u','ses_1',?)", (j({"type": "text", "text": "hi I am Alice"}),)),
            ("INSERT INTO part VALUES ('p2','msg_a','ses_1',?)", (j({"type": "reasoning", "text": "user wants login"}),)),
            ("INSERT INTO part VALUES ('p3','msg_a','ses_1',?)", (j({"type": "text", "text": "Sure, Alice."}),)),
            ("INSERT INTO part VALUES ('p4','msg_a','ses_1',?)", (j({"type": "tool", "tool": "bash", "state": {
                "status": "completed", "input": {"command": "ls /home/alice"}, "output": "notes.txt"}}),)),
            ("INSERT INTO session_message VALUES ('m2','ses_1','user',?)", (j({"text": "v2 prompt"}),)),
            ("INSERT INTO account VALUES ('a','alice@x.org','https://kilo.ai','tok-A','tok-R')", ()),
            ("INSERT INTO control_account VALUES ('alice@x.org','https://kilo.ai','tok-C')", ()),
            ("INSERT INTO credential VALUES ('c','openrouter','sk-SECRET')", ()),
            ("INSERT INTO kilo_board VALUES ('ses_1','Alice wants the login fixed','m2')", ()),
            ("INSERT INTO kilo_board_message VALUES ('b1','ses_1',1,'ses_2','ses_1','note','login.ts done, Alice')", ()),
        ])
        _db(os.path.join(self.data, "opencode-dev.db"), [])   # pre-rename channel db
        st = os.path.join(self.data, "storage")
        _write(os.path.join(st, "message", "ses_old", "msg_ou.json"), {"id": "msg_ou", "role": "user"})
        _write(os.path.join(st, "part", "msg_ou", "prt_a.json"),
               {"id": "prt_a", "messageID": "msg_ou", "type": "text", "text": "old human"})
        _write(os.path.join(self.home, ".local", "share", "kilo", "auth.json"), {"kilo": {"key": "sk-AUTH"}})
        self.reader = KiloReader(self.home)

    def tearDown(self):
        shutil.rmtree(self.home)

    def kinds(self):
        out = {}
        for src in self.reader.sources():
            for rec in self.reader.records(src):
                for k, s in self.reader.texts(self.reader.structural(rec)):
                    out.setdefault(s, set()).add(k)
        return out

    def test_discovered(self):
        names = [r.name for r in all_readers(self.home)]
        self.assertIn("kilo", names)
        self.assertIn("kilo-cli-legacy", names)

    def test_sources(self):
        rels = [s.rel for s in self.reader.sources()]
        self.assertEqual(rels[:2], ["kilo.db", "opencode-dev.db"])
        self.assertIn("storage/part/msg_ou/prt_a.json", rels)
        self.assertNotIn("auth.json", " ".join(rels))
        self.assertTrue(all(s.agent == "kilo" for s in self.reader.sources()))
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(KiloReader(empty).sources()), [])

    def test_no_secrets(self):
        src = next(s for s in self.reader.sources() if s.rel == "kilo.db")
        recs = list(self.reader.records(src))
        tables = {r["table"] for r in recs}
        self.assertFalse(tables & {"account", "control_account", "credential"})
        self.assertIn("kilo_board_message", tables)
        dump = json.dumps(recs)
        for secret in ("tok-A", "tok-R", "tok-C", "sk-SECRET"):
            self.assertNotIn(secret, dump)

    def test_kinds(self):
        k = self.kinds()
        self.assertEqual(k["hi I am Alice"], {"human"})
        self.assertEqual(k["Sure, Alice."], {"assistant"})
        self.assertEqual(k["user wants login"], {"thinking"})
        self.assertEqual(k["ls /home/alice"], {"tool_input"})
        self.assertEqual(k["notes.txt"], {"tool_result"})
        self.assertEqual(k["v2 prompt"], {"human"})
        self.assertEqual(k["Alice wants the login fixed"], {"human"})
        self.assertEqual(k["login.ts done, Alice"], {"assistant"})
        self.assertEqual(k["old human"], {"human"})
        self.assertEqual(k["fix login"], {"other"})

    def test_every_string_reported(self):
        for src in self.reader.sources():
            for rec in self.reader.records(src):
                rec = self.reader.structural(rec)
                self.assertEqual(sorted(leaves(rec)), sorted(s for _, s in self.reader.texts(rec)))


class KiloCliLegacyReaderTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        t = os.path.join(self.home, ".kilocode", "cli", "global", "tasks", "1760000000000")
        _write(os.path.join(t, "api_conversation_history.json"), [
            {"role": "user", "content": [{"type": "text", "text": "<task>\nFix it, I am Bob\n</task>"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "On it."}]},
        ])
        _write(os.path.join(t, "ui_messages.json"), [{"ts": 1, "type": "say", "say": "task", "text": "Fix it, I am Bob"}])
        self.reader = KiloCliLegacyReader(self.home)

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_sources_and_kinds(self):
        srcs = list(self.reader.sources())
        self.assertEqual(sorted(s.rel for s in srcs), [
            "kilocode-cli/tasks/1760000000000/api_conversation_history.json",
            "kilocode-cli/tasks/1760000000000/ui_messages.json"])
        k = {}
        for src in srcs:
            for rec in self.reader.records(src):
                rec = self.reader.structural(rec)
                pairs = list(self.reader.texts(rec))
                self.assertEqual(sorted(leaves(rec)), sorted(s for _, s in pairs))
                for kind, s in pairs:
                    k.setdefault(s, set()).add(kind)
        self.assertIn("human", k["Fix it, I am Bob"])
        self.assertEqual(k["On it."], {"assistant"})

    def test_not_installed(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(KiloCliLegacyReader(empty).sources()), [])


if __name__ == "__main__":
    unittest.main()
