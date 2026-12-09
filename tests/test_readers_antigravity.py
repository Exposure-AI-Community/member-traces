import json
import os
import sqlite3
import tempfile
import unittest
from collections import Counter

from mt.readers._shared import decode_proto, parse_pbtxt
from mt.readers.antigravity import AntigravityReader
from mt.readers.base import leaves


def _v(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def ld(field, payload):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return _v(field << 3 | 2) + _v(len(payload)) + payload


def vi(field, n):
    return _v(field << 3) + _v(n)


CID = "11111111-2222-3333-4444-555555555555"


class ProtoTest(unittest.TestCase):
    def test_decode(self):
        msg = vi(1, 150) + ld(2, "héllo Alice") + ld(3, ld(1, "inner") + vi(2, 7)) + ld(4, "a") + ld(4, "b") \
            + ld(5, b"\xff\xd8\xff\xe0" + bytes(range(256)))
        d = decode_proto(msg)
        self.assertEqual(d["1"], 150)
        self.assertEqual(d["2"], "héllo Alice")
        self.assertEqual(d["3"], {"1": "inner", "2": 7})
        self.assertEqual(d["4"], ["a", "b"])
        self.assertEqual(d["5"], {"_bytes": 260})
        self.assertEqual(decode_proto(os.urandom(0) + b"\xff\xff\xff"), {"_bytes": 3})

    def test_pbtxt(self):
        d = parse_pbtxt('title:"Caf\\303\\251 \\"x\\"" a { b: 1 b: 2 c: "y" } e: ENUM_V # c\n')
        self.assertEqual(d, {"title": 'Café "x"', "a": {"b": ["1", "2"], "c": "y"}, "e": "ENUM_V"})


class AntigravityReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        root = os.path.join(self.home, ".gemini", "antigravity-cli")
        for d in ("conversations", "annotations", "implicit",
                  "brain/%s/.system_generated/logs/media" % CID,
                  "brain/%s/.system_generated/steps/3" % CID):
            os.makedirs(os.path.join(root, d))
        self.db = os.path.join(root, "conversations", CID + ".db")
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE steps (idx integer, step_type integer, step_payload blob)")
        con.execute("CREATE TABLE trajectory_meta (trajectory_id text, cascade_id text)")
        rows = [
            (0, 14, ld(19, ld(2, "I am Alice") + ld(3, ld(1, "I am Alice")))),
            (1, 15, ld(20, ld(1, "Hi Alice") + ld(3, "thinking about Alice") + ld(7, ld(3, '{"p":"/home/alice"}'))
                       ) + ld(5, ld(9, "meta"))),
            (2, 132, ld(140, ld(2, ld(1, "file of Alice") + ld(4, ld(2, b"\xff\xd8\xff" + bytes(300)))))),
            (3, 101, ld(114, ld(1, "system text"))),
        ]
        con.executemany("INSERT INTO steps VALUES (?,?,?)", rows)
        con.execute("INSERT INTO trajectory_meta VALUES (?, ?)", (CID, CID))
        con.commit()
        con.close()
        with open(os.path.join(root, "conversations", "enc.pb"), "wb") as fh:
            fh.write(b"\xff\xfe\x07\x13" * 60)
        with open(os.path.join(root, "implicit", "x.pb"), "wb") as fh:
            fh.write(b"\x8c\xff\xff\xff" * 60)
        with open(os.path.join(root, "jetbox_summaries_proto.pb"), "wb") as fh:
            fh.write(ld(1, ld(1, CID) + ld(2, "Summary of Alice work")))
        with open(os.path.join(root, "annotations", CID + ".pbtxt"), "w") as fh:
            fh.write('title:"Alice task"')
        con = sqlite3.connect(os.path.join(root, "conversation_summaries.db"))
        con.execute("CREATE TABLE conversation_summaries (conversation_id text, title text, preview text)")
        con.execute("INSERT INTO conversation_summaries VALUES (?, 'Alice', 'preview Alice')", (CID,))
        con.execute("CREATE TABLE conversations_fts_data (id INTEGER PRIMARY KEY, block BLOB)")
        con.execute("INSERT INTO conversations_fts_data VALUES (1, x'00010203')")
        con.commit()
        con.close()
        for name in ("settings.json", "cli.log", "jetski_state.pbtxt"):
            with open(os.path.join(root, name), "w") as fh:
                fh.write("{}")
        sg = os.path.join(root, "brain", CID, ".system_generated")
        with open(os.path.join(sg, "logs", "transcript_full.jsonl"), "w") as fh:
            for r in [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "I am Alice"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Hi Alice",
                 "thinking": "thinking about Alice", "tool_calls": [{"name": "read_file", "args": {"p": "/home/alice"}}]},
                {"step_index": 2, "source": "MODEL", "type": "GENERIC", "content": "file of Alice"},
                {"step_index": 3, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "system text"},
            ]:
                fh.write(json.dumps(r) + "\n")
        with open(os.path.join(sg, "logs", "media", "shot.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8\xff\xe0\0\0")
        with open(os.path.join(sg, "steps", "3", "output.txt"), "w") as fh:
            fh.write("ls output for Alice")
        with open(os.path.join(root, "brain", CID, "task.md"), "w") as fh:
            fh.write("# Alice plan")
        self.r = AntigravityReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        rels = sorted(s.rel for s in self.r.sources())
        b = "antigravity-cli/brain/%s/" % CID
        self.assertEqual(rels, sorted([
            "antigravity-cli/conversations/%s.db" % CID,
            "antigravity-cli/conversation_summaries.db",
            "antigravity-cli/jetbox_summaries_proto.pb",
            "antigravity-cli/annotations/%s.pbtxt" % CID,
            b + ".system_generated/logs/transcript_full.jsonl",
            b + ".system_generated/steps/3/output.txt",
            b + "task.md",
        ]))

    def test_missing(self):
        self.assertEqual(list(AntigravityReader(os.path.join(self.home, "x")).sources()), [])

    def test_kinds_and_read_only(self):
        with open(self.db, "rb") as fh:
            before = fh.read()
        kinds = {}
        tables = []
        for s in self.r.sources():
            for rec in self.r.records(s):
                if "table" in rec:
                    tables.append(rec["table"])
                rec = self.r.structural(rec)
                t = list(self.r.texts(rec))
                self.assertEqual(Counter(leaves(rec)), Counter(x for _, x in t), rec)
                for k, x in t:
                    kinds.setdefault(x, set()).add(k)
        with open(self.db, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertNotIn("conversations_fts_data", tables)
        self.assertEqual(kinds["I am Alice"], {"human"})
        self.assertEqual(kinds["Hi Alice"], {"assistant"})
        self.assertEqual(kinds["thinking about Alice"], {"thinking"})
        self.assertEqual(kinds['{"p":"/home/alice"}'], {"tool_input"})
        self.assertEqual(kinds["/home/alice"], {"tool_input"})
        self.assertEqual(kinds["file of Alice"], {"tool_result"})
        self.assertEqual(kinds["system text"], {"other"})
        self.assertEqual(kinds["meta"], {"other"})
        self.assertEqual(kinds["ls output for Alice"], {"tool_result"})
        self.assertEqual(kinds["# Alice plan"], {"other"})
        self.assertEqual(kinds["Alice task"], {"other"})
        self.assertEqual(kinds["Summary of Alice work"], {"other"})
        self.assertEqual(kinds["preview Alice"], {"other"})


if __name__ == "__main__":
    unittest.main()
