import hashlib
import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers import all_readers
from mt.readers.cursor import CursorReader, _pb


def _read(p):
    with open(p, "rb") as fh:
        return fh.read()


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field_bytes(num, payload):
    return _varint(num << 3 | 2) + _varint(len(payload)) + payload


def _field_int(num, value):
    return _varint(num << 3) + _varint(value)


class CursorFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self.reader = CursorReader(self.home)

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, *parts):
        p = os.path.join(self.home, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def kinds(self, rec):
        out = {}
        for kind, s in self.reader.texts(self.reader.structural(rec)):
            out.setdefault(s, set()).add(kind)
        return out

    def all_records(self):
        return {s.rel: list(self.reader.records(s)) for s in self.reader.sources()}

    # ---- fixtures ----

    def make_global_db(self, base=(".config", "Cursor")):
        p = self.path(*base, "User", "globalStorage", "state.vscdb")
        conn = sqlite3.connect(p)
        conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        composer = {"_v": 3, "composerId": "c1", "name": "Fix login", "text": "draft words",
                    "fullConversationHeadersOnly": [{"bubbleId": "b1", "type": 1}, {"bubbleId": "b2", "type": 2}]}
        user = {"_v": 3, "type": 1, "bubbleId": "b1", "text": "please fix the login page",
                "richText": json.dumps({"root": {"children": [{"text": "please fix the login page"}]}}),
                "context": {"fileSelections": [{"uri": "file:///src/app.py"}]}}
        bot = {"_v": 3, "type": 2, "bubbleId": "b2", "text": "I changed app.py",
               "thinking": {"text": "the session cookie expires", "signature": "SIGSIGSIG"},
               "toolFormerData": {"tool": 5, "name": "read_file", "params": "{\"path\": \"app.py\"}",
                                  "rawArgs": "{\"path\": \"app.py\"}", "result": "def login(): pass",
                                  "status": "completed"}}
        rows = [("composerData:c1", json.dumps(composer)),
                ("bubbleId:c1:b1", json.dumps(user)),
                ("bubbleId:c1:b2", json.dumps(bot).encode("utf-8")),   # BLOB-typed value
                ("checkpointId:c1:x", "not json at all")]
        conn.executemany("INSERT INTO cursorDiskKV VALUES (?, ?)", rows)
        conn.executemany("INSERT INTO ItemTable VALUES (?, ?)", [
            ("cursorAuth/accessToken", "eyJsecret"),
            ("aiService.prompts", json.dumps([{"text": "old prompt text", "commandType": 4}])),
            ("workbench.colorTheme", "dark"),
        ])
        conn.commit()
        conn.close()
        return p

    def make_workspace_db(self):
        p = self.path(".config", "Cursor", "User", "workspaceStorage", "abc123", "state.vscdb")
        conn = sqlite3.connect(p)
        conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        chat = {"tabs": [{"tabId": "t1", "chatTitle": "Panel chat", "bubbles": [
            {"type": "user", "id": "u1", "text": "panel question"},
            {"type": "ai", "id": "a1", "text": "panel answer", "rawText": "panel answer"}]}]}
        conn.execute("INSERT INTO ItemTable VALUES (?, ?)",
                     ("workbench.panel.aichat.view.aichat.chatdata", json.dumps(chat)))
        conn.commit()
        conn.close()
        with open(self.path(".config", "Cursor", "User", "workspaceStorage", "abc123", "workspace.json"), "w") as fh:
            json.dump({"folder": "file:///work/proj"}, fh)

    def make_transcripts(self):
        root = (".cursor", "projects", "work-proj", "agent-transcripts")
        lines = [
            {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>add tests</user_query>"}]}},
            {"role": "assistant", "message": {"content": [
                {"type": "text", "text": "Adding tests now"},
                {"type": "tool_use", "name": "Shell", "input": {"command": "pytest -q"}}]}},
        ]
        with open(self.path(*root, "s1", "s1.jsonl"), "w") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
            fh.write("\n{broken\n")
        with open(self.path(*root, "s1", "subagents", "s2.jsonl"), "w") as fh:
            fh.write(json.dumps(lines[0]) + "\n")
        with open(self.path(*root, "old.txt"), "w") as fh:
            fh.write("user:\n<user_query>hello there</user_query>\n\nassistant:\n[Thinking] hmm\nhi back\n")

    def make_cli_store(self):
        d = (".cursor", "chats", "0123abcd", "chat-1")
        p = self.path(*d, "store.db")
        msgs = [{"role": "system", "content": "you are an agent"},
                {"role": "user", "content": [{"type": "text", "text": "<user_info>os</user_info><user_query>rename foo</user_query>"}]},
                {"role": "assistant", "content": [
                    {"type": "reasoning", "text": "need grep first"},
                    {"type": "text", "text": "Renaming foo"},
                    {"type": "tool-call", "toolCallId": "tc1", "toolName": "grep", "args": {"pattern": "foo"}}]},
                {"role": "tool", "content": [{"type": "tool-result", "toolCallId": "tc1", "toolName": "grep",
                                              "result": "src/foo.py:1"}]}]
        blobs = []
        ids = []
        for m in msgs:
            data = json.dumps(m).encode("utf-8")
            digest = hashlib.sha256(data).digest()
            ids.append(digest)
            blobs.append((digest.hex(), data))
        root = b"".join(_field_bytes(1, i) for i in ids) + _field_int(26, 1765000000000) + \
            _field_bytes(3, b"turn text in protobuf")
        root_id = hashlib.sha256(root).hexdigest()
        blobs.append((root_id, root))
        meta = json.dumps({"agentId": "chat-1", "name": "Rename foo", "latestRootBlobId": root_id})
        conn = sqlite3.connect(p)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE blobs (id TEXT PRIMARY KEY, data BLOB)")
        conn.execute("INSERT INTO meta VALUES ('0', ?)", (meta.encode("utf-8").hex(),))
        conn.executemany("INSERT INTO blobs VALUES (?, ?)", blobs)
        conn.commit()
        conn.close()
        with open(self.path(*d, "meta.json"), "w") as fh:
            json.dump({"title": "Rename foo", "cwd": "/work/proj"}, fh, indent=2)
        return p, root_id


class TestCursorReader(CursorFixture):
    def test_registered(self):
        self.assertIn("cursor", [r.name for r in all_readers(self.home)])

    def test_not_installed(self):
        self.assertEqual(list(self.reader.sources()), [])

    def test_sources_layout(self):
        self.make_global_db()
        self.make_workspace_db()
        self.make_transcripts()
        self.make_cli_store()
        rels = [s.rel for s in self.reader.sources()]
        self.assertEqual(rels, [
            "globalStorage/state.vscdb",
            "workspaceStorage/abc123/workspace.json",
            "workspaceStorage/abc123/state.vscdb",
            "projects/work-proj/agent-transcripts/old.txt",
            "projects/work-proj/agent-transcripts/s1/s1.jsonl",
            "projects/work-proj/agent-transcripts/s1/subagents/s2.jsonl",
            "chats/0123abcd/chat-1/meta.json",
            "chats/0123abcd/chat-1/store.db",
        ])
        for s in self.reader.sources():
            self.assertEqual(s.agent, "cursor")
            self.assertTrue(os.path.isfile(s.path))

    def test_macos_and_windows_paths(self):
        self.make_global_db(("Library", "Application Support", "Cursor"))
        self.assertEqual([s.rel for s in self.reader.sources()], ["globalStorage/state.vscdb"])
        self._tmp.cleanup()
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self.reader = CursorReader(self.home)
        self.make_global_db(("AppData", "Roaming", "Cursor"))
        self.assertEqual([s.rel for s in self.reader.sources()], ["globalStorage/state.vscdb"])

    def test_global_db_records_and_kinds(self):
        p = self.make_global_db()
        before = _read(p)
        recs = self.all_records()["globalStorage/state.vscdb"]
        self.assertEqual(_read(p), before)                 # store untouched
        self.assertEqual(sorted(os.listdir(os.path.dirname(p))), ["state.vscdb"])  # no -wal/-shm left behind
        keys = [r["key"] for r in recs]
        self.assertIn("bubbleId:c1:b2", keys)
        self.assertIn("aiService.prompts", keys)
        self.assertNotIn("cursorAuth/accessToken", keys)
        self.assertNotIn("workbench.colorTheme", keys)
        by = {r["key"]: r for r in recs}
        self.assertEqual(by["checkpointId:c1:x"]["value"], "not json at all")
        for r in recs:
            json.dumps(r)

        k = self.kinds(by["bubbleId:c1:b1"])
        self.assertEqual(k["please fix the login page"], {"human"})
        self.assertIn("human", [kk for s, ks in k.items() if s.startswith("{\"root\"") for kk in ks])
        self.assertEqual(k["file:///src/app.py"], {"other"})

        k = self.kinds(by["bubbleId:c1:b2"])
        self.assertEqual(k["I changed app.py"], {"assistant"})
        self.assertEqual(k["the session cookie expires"], {"thinking"})
        self.assertEqual(k["{\"path\": \"app.py\"}"], {"tool_input"})
        self.assertEqual(k["read_file"], {"tool_input"})
        self.assertEqual(k["def login(): pass"], {"tool_result"})
        self.assertNotIn("SIGSIGSIG", k)                              # opaque signature emptied

        k = self.kinds(by["composerData:c1"])
        self.assertEqual(k["draft words"], {"human"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertEqual(self.kinds(by["aiService.prompts"])["old prompt text"], {"human"})

    def test_workspace_chat_panel(self):
        self.make_workspace_db()
        recs = self.all_records()
        (rec,) = recs["workspaceStorage/abc123/state.vscdb"]
        k = self.kinds(rec)
        self.assertEqual(k["panel question"], {"human"})
        self.assertEqual(k["panel answer"], {"assistant"})
        self.assertEqual(k["Panel chat"], {"other"})
        self.assertEqual(recs["workspaceStorage/abc123/workspace.json"], [{"folder": "file:///work/proj"}])

    def test_transcripts(self):
        self.make_transcripts()
        recs = self.all_records()
        jl = recs["projects/work-proj/agent-transcripts/s1/s1.jsonl"]
        self.assertEqual(len(jl), 3)
        self.assertEqual(jl[2], {"_unparsed": "{broken"})
        self.assertEqual(self.kinds(jl[0])["<user_query>add tests</user_query>"], {"human"})
        k = self.kinds(jl[1])
        self.assertEqual(k["Adding tests now"], {"assistant"})
        self.assertEqual(k["pytest -q"], {"tool_input"})
        self.assertEqual(k["Shell"], {"tool_input"})

        txt = recs["projects/work-proj/agent-transcripts/old.txt"]
        self.assertEqual([r["role"] for r in txt], ["user", "assistant"])
        self.assertEqual(self.kinds(txt[0])[txt[0]["text"]], {"human"})
        self.assertEqual(self.kinds(txt[1])[txt[1]["text"]], {"assistant"})

    def test_cli_store(self):
        p, root_id = self.make_cli_store()
        files_before = sorted(os.listdir(os.path.dirname(p)))
        recs = self.all_records()["chats/0123abcd/chat-1/store.db"]
        self.assertEqual(sorted(os.listdir(os.path.dirname(p))), files_before)
        meta = [r for r in recs if r["table"] == "meta"]
        self.assertEqual(meta[0]["value"]["latestRootBlobId"], root_id)
        self.assertEqual(meta[0]["value"]["name"], "Rename foo")
        blobs = [r for r in recs if r["table"] == "blobs"]
        self.assertEqual([b["encoding"] for b in blobs], ["json"] * 4 + ["protobuf"])
        for r in recs:
            json.dumps(r)

        kinds = {}
        for r in recs:
            for s, ks in self.kinds(r).items():
                kinds.setdefault(s, set()).update(ks)
        self.assertEqual(kinds["you are an agent"], {"other"})
        self.assertEqual(kinds["<user_info>os</user_info><user_query>rename foo</user_query>"], {"human"})
        self.assertEqual(kinds["need grep first"], {"thinking"})
        self.assertEqual(kinds["Renaming foo"], {"assistant"})
        self.assertEqual(kinds["foo"], {"tool_input"})
        self.assertEqual(kinds["src/foo.py:1"], {"tool_result"})
        self.assertIn("turn text in protobuf", kinds)

        root = blobs[-1]["value"]
        self.assertEqual(root[0][1], "id:" + blobs[0]["id"])
        self.assertIn([26, 1765000000000], root)

        meta_json = self.all_records()["chats/0123abcd/chat-1/meta.json"]
        self.assertEqual(meta_json, [{"title": "Rename foo", "cwd": "/work/proj"}])

    def test_wal_only_store_is_read(self):
        # Rows still only in the -wal file must be exported, and the original -wal must stay as it was.
        p = self.path(".cursor", "chats", "ff", "chat-2", "store.db")
        conn = sqlite3.connect(p)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE blobs (id TEXT PRIMARY KEY, data BLOB)")
        conn.execute("INSERT INTO blobs VALUES ('x', ?)", (json.dumps({"role": "user", "content": "in wal"}).encode(),))
        conn.commit()
        wal = _read(p + "-wal")
        try:
            recs = self.all_records()["chats/ff/chat-2/store.db"]
        finally:
            self.assertEqual(_read(p + "-wal"), wal)
            conn.close()
        self.assertEqual(recs[0]["value"], {"role": "user", "content": "in wal"})

    def test_pb_rejects_garbage(self):
        self.assertIsNone(_pb(b"\x07\x01"))        # wire type 7 does not exist
        self.assertIsNone(_pb(b"\x0a\x05ab"))      # length past the end


if __name__ == "__main__":
    unittest.main()
