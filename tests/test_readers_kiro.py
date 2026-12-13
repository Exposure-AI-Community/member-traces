import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers.kiro import KiroReader

KINDS = {"human", "assistant", "thinking", "tool_input", "tool_result", "other"}

# ConversationState as kiro-cli / q chat serializes it (serde, externally tagged enums).
STATE = {
    "conversation_id": "c-1",
    "next_message": None,
    "history": [
        {"user": {"additional_context": "", "env_context": {"env_state": {
            "operating_system": "linux", "current_working_directory": "/w/proj", "environment_variables": []}},
            "content": {"Prompt": {"prompt": "ask Carol about the bug"}},
            "timestamp": "2025-01-01T00:00:00+00:00",
            "images": [{"format": "Png", "source": {"Bytes": [137, 80, 78, 71]}}]},
         "assistant": {"ToolUse": {"message_id": "m1", "content": "Reading the file", "tool_uses": [
             {"id": "t1", "name": "fs_read", "orig_name": "fs_read",
              "args": {"path": "/w/proj/a.py"}, "orig_args": {"path": "/w/proj/a.py"}}]}},
         "request_metadata": {"message_id": "m1", "model_id": "claude"}},
        {"user": {"additional_context": "", "env_context": {"env_state": None},
                  "content": {"ToolUseResults": {"tool_use_results": [
                      {"tool_use_id": "t1", "content": [{"Text": "print(1)"}, {"Json": {"ok": "json out"}}],
                       "status": "Success"}]}},
                  "timestamp": None, "images": None},
         "assistant": {"Response": {"message_id": "m2", "content": "Done, Carol"}}},
    ],
    "transcript": ["> ask Carol about the bug", "Reading the file\n[Tool uses: fs_read]"],
    "latest_summary": ["summary so far", {"message_id": "m3"}],
    "checkpoint_manager": {"pending_user_message": "pending words", "checkpoints": [
        {"tag": "1", "description": "d", "history_snapshot": [
            {"user": {"content": {"Prompt": {"prompt": "old prompt"}}},
             "assistant": {"Response": {"message_id": None, "content": "old answer"}}}]}]},
    "mcp_enabled": True,
}

MESSAGES = [
    {"id": "1", "timestamp": 1, "payload": {"type": "user", "content": "please fix Dave's code", "source": "chat",
                                            "environmentContext": "env"}},
    {"id": "2", "timestamp": 2, "payload": {"type": "assistant", "operationType": "Reasoning", "content": "think hard"}},
    {"id": "3", "timestamp": 3, "payload": {"type": "assistant", "operationType": "Say", "content": "On it"}},
    {"id": "4", "timestamp": 4, "payload": {"type": "tool_call", "toolCallId": "x", "toolName": "execute_bash",
                                            "args": {"command": "ls /w"}, "status": "done"}},
    {"id": "5", "timestamp": 5, "payload": {"type": "tool_result", "toolCallId": "x", "content": "a.py", "success": True}},
    {"id": "6", "timestamp": 6, "payload": {"type": "user", "content": "hook text", "source": "hook"}},
    {"id": "7", "timestamp": 7, "payload": {"type": "turn_end"}},
]

LEGACY_CLI = [
    {"kind": "Prompt", "data": {"content": [{"kind": "text", "data": "legacy prompt"}]}},
    {"kind": "AssistantMessage", "data": {"content": [
        {"kind": "text", "data": "legacy answer"},
        {"kind": "toolUse", "data": {"toolUseId": "u", "name": "read", "input": {"path": "/legacy"}}}]}},
    {"kind": "ToolResults", "data": {"content": [
        {"kind": "toolResult", "data": {"toolUseId": "u", "content": [{"kind": "text", "data": "legacy out"}]}}]}},
]

IDE_SESSION = {"sessionId": "s1", "title": "t", "workspaceDirectory": "/w", "history": [
    {"message": {"role": "user", "content": [{"type": "text", "text": "ide prompt"}]}, "executionId": "e1"},
    {"message": {"role": "assistant", "content": "ide answer"}},
]}
EXECUTION = {"executionId": "e1", "actions": [
    {"actionType": "say", "output": {"message": "exec says"}},
    {"actionType": "reasoning", "output": {"message": "exec thinks"}},
    {"actionType": "userMessage", "message": "exec user"},
    {"actionType": "readFile", "input": {"file": "/ide/f.py"}, "output": {"content": "file body"}},
]}
CHAT = {"executionId": "e2", "chat": [{"role": "human", "content": "chat human"},
                                      {"role": "bot", "content": "chat bot"},
                                      {"role": "tool", "content": "chat tool"}]}


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data if isinstance(data, str) else json.dumps(data))


def _make_db(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE state (key TEXT PRIMARY KEY, value BLOB);
        CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE history (id INTEGER PRIMARY KEY, command TEXT);
        CREATE TABLE conversations (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE conversations_v2 (key TEXT NOT NULL, conversation_id TEXT NOT NULL, value TEXT NOT NULL,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY (key, conversation_id));
    """)
    con.execute("INSERT INTO auth_kv VALUES ('codewhisperer:odic:token', 'SECRET-TOKEN')")
    con.execute("INSERT INTO state VALUES ('telemetryUserId', 'SECRET-STATE')")
    con.execute("INSERT INTO history (command) VALUES ('SECRET-SHELL')")
    con.execute("INSERT INTO conversations VALUES ('/w/proj', ?)", (json.dumps(STATE),))
    con.execute("INSERT INTO conversations_v2 VALUES ('/w/proj', 'c-1', ?, 1, 2)", (json.dumps(STATE),))
    con.commit()
    con.close()


class KiroReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        h = self.home = self.tmp.name
        _make_db(os.path.join(h, ".local", "share", "kiro-cli", "data.sqlite3"))
        _make_db(os.path.join(h, ".local", "share", "amazon-q", "data.sqlite3"))
        _make_db(os.path.join(h, "Library", "Application Support", "kiro-cli", "data.sqlite3"))
        _make_db(os.path.join(h, "AppData", "Local", "amazon-q", "data.sqlite3"))
        s = os.path.join(h, ".kiro", "sessions")
        sess = os.path.join(s, "0123456789abcdef", "sess_abc")
        _write(os.path.join(sess, "session.json"), {"id": "sess_abc", "title": "Fix", "workspacePaths": ["/w"]})
        _write(os.path.join(sess, "messages.jsonl"), "\n".join(json.dumps(x) for x in MESSAGES) + "\n")
        _write(os.path.join(sess, "tool-outputs", "x.txt"), "long tool output")
        _write(os.path.join(sess, "sub-executions", "sub1.jsonl"), json.dumps(MESSAGES[0]) + "\n")
        _write(os.path.join(sess, "snapshots", "a.py.json"), "{}")
        _write(os.path.join(s, "cli", "u1.jsonl"), "\n".join(json.dumps(x) for x in LEGACY_CLI) + "\n")
        _write(os.path.join(s, "cli", "u1.json"), {"session_id": "u1", "cwd": "/w"})
        g = os.path.join(h, ".config", "Kiro", "User", "globalStorage", "kiro.kiroagent")
        _write(os.path.join(g, "workspace-sessions", "L3c_", "sessions.json"), [{"sessionId": "s1"}])
        _write(os.path.join(g, "workspace-sessions", "L3c_", "s1.json"), IDE_SESSION)
        _write(os.path.join(g, "workspace-sessions", "L3c_", "._migration-s1.json"), {})
        ws = "a" * 32
        _write(os.path.join(g, ws, "414d1636299d2b9e4ce7e17fb11f63e9", "b" * 32), EXECUTION)
        _write(os.path.join(g, ws, "74a08cf8613c7dec4db7b264470db812", "c" * 32), {"file": "checkpoint"})
        _write(os.path.join(g, ws, "x.chat"), CHAT)
        _write(os.path.join(g, "profile.json"), {"arn": "SECRET-ARN"})
        _write(os.path.join(g, "config.json"), {})
        self.reader = KiroReader(h)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        rels = sorted(s.rel for s in self.reader.sources())
        g = ".config/Kiro/User/globalStorage/kiro.kiroagent/"
        self.assertEqual(rels, sorted([
            ".local/share/kiro-cli/data.sqlite3",
            ".local/share/amazon-q/data.sqlite3",
            "Library/Application Support/kiro-cli/data.sqlite3",
            "AppData/Local/amazon-q/data.sqlite3",
            ".kiro/sessions/0123456789abcdef/sess_abc/session.json",
            ".kiro/sessions/0123456789abcdef/sess_abc/messages.jsonl",
            ".kiro/sessions/0123456789abcdef/sess_abc/tool-outputs/x.txt",
            ".kiro/sessions/0123456789abcdef/sess_abc/sub-executions/sub1.jsonl",
            ".kiro/sessions/cli/u1.jsonl",
            ".kiro/sessions/cli/u1.json",
            g + "workspace-sessions/L3c_/sessions.json",
            g + "workspace-sessions/L3c_/s1.json",
            g + "a" * 32 + "/414d1636299d2b9e4ce7e17fb11f63e9/" + "b" * 32,
            g + "a" * 32 + "/x.chat",
        ]))
        self.assertTrue(all(s.agent == "kiro" and os.path.isfile(s.path) for s in self.reader.sources()))

    def _src(self, suffix):
        return next(s for s in self.reader.sources() if s.rel.endswith(suffix))

    def test_sqlite_only_chat_tables(self):
        recs = list(self.reader.records(self._src("kiro-cli/data.sqlite3")))
        self.assertEqual(sorted(r["table"] for r in recs), ["conversations", "conversations_v2"])
        v2 = next(r for r in recs if r["table"] == "conversations_v2")
        self.assertEqual(v2["conversation_id"], "c-1")
        self.assertEqual(v2["value"]["history"][0]["user"]["content"]["Prompt"]["prompt"], "ask Carol about the bug")
        dump = json.dumps(recs)
        for secret in ("SECRET-TOKEN", "SECRET-STATE", "SECRET-SHELL", "auth_kv"):
            self.assertNotIn(secret, dump)

    def test_corrupt_db(self):
        p = os.path.join(self.home, ".local", "share", "kiro-cli", "data.sqlite3")
        with open(p, "wb") as fh:
            fh.write(b"not a database at all" * 100)
        recs = list(self.reader.records(self._src("kiro-cli/data.sqlite3")))
        self.assertTrue(all(r["table"] == "_error" for r in recs))

    def _kinds(self, recs):
        k = {}
        for rec in recs:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        for kinds in k.values():
            self.assertTrue(kinds <= KINDS)
        return k

    def test_texts_cli_db(self):
        recs = list(self.reader.records(self._src("kiro-cli/data.sqlite3")))
        k = self._kinds(recs)
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["> ask Carol about the bug"], {"human"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["Reading the file\n[Tool uses: fs_read]"], {"assistant"})
        self.assertEqual(k["Done, Carol"], {"assistant"})
        self.assertEqual(k["/w/proj/a.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["json out"], {"tool_result"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["pending words"], {"human"})
        self.assertEqual(k["old prompt"], {"human"})
        self.assertEqual(k["old answer"], {"assistant"})
        self.assertEqual(k["/w/proj"], {"other"})
        self.assertEqual(k["prompt"], {"other"})
        src = recs[0]["value"]["history"][0]["user"]["images"][0]["source"]
        self.assertTrue(self.reader.structural({"Bytes": src["Bytes"]})["Bytes"].startswith("[removed:"))

    def test_texts_sessions(self):
        k = self._kinds(self.reader.records(self._src("sess_abc/messages.jsonl")))
        self.assertEqual(k["please fix Dave's code"], {"human"})
        self.assertEqual(k["think hard"], {"thinking"})
        self.assertEqual(k["On it"], {"assistant"})
        self.assertEqual(k["ls /w"], {"tool_input"})
        self.assertEqual(k["a.py"], {"tool_result"})
        self.assertEqual(k["hook text"], {"other"})
        self.assertEqual(k["env"], {"other"})
        k = self._kinds(self.reader.records(self._src("tool-outputs/x.txt")))
        self.assertEqual(k["long tool output"], {"tool_result"})
        k = self._kinds(self.reader.records(self._src("cli/u1.jsonl")))
        self.assertEqual(k["legacy prompt"], {"human"})
        self.assertEqual(k["legacy answer"], {"assistant"})
        self.assertEqual(k["/legacy"], {"tool_input"})
        self.assertEqual(k["legacy out"], {"tool_result"})

    def test_texts_ide_legacy(self):
        k = self._kinds(self.reader.records(self._src("L3c_/s1.json")))
        self.assertEqual(k["ide prompt"], {"human"})
        self.assertEqual(k["ide answer"], {"assistant"})
        k = self._kinds(self.reader.records(self._src("b" * 32)))
        self.assertEqual(k["exec says"], {"assistant"})
        self.assertEqual(k["exec thinks"], {"thinking"})
        self.assertEqual(k["exec user"], {"human"})
        self.assertEqual(k["/ide/f.py"], {"tool_input"})
        self.assertEqual(k["file body"], {"tool_result"})
        k = self._kinds(self.reader.records(self._src("x.chat")))
        self.assertEqual(k["chat human"], {"human"})
        self.assertEqual(k["chat bot"], {"assistant"})
        self.assertEqual(k["chat tool"], {"tool_result"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(KiroReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".kiro", "sessions"))
            os.makedirs(os.path.join(empty, ".config", "Kiro", "User"))
            self.assertEqual(list(KiroReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import all_readers, kiro
        self.assertIs(kiro.READER, KiroReader)
        self.assertTrue(any(isinstance(r, KiroReader) for r in all_readers(self.home)))


if __name__ == "__main__":
    unittest.main()
