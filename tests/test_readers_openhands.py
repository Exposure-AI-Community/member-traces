import json
import os
import sqlite3
import tempfile
import unittest

from mt.readers.openhands import OpenhandsReader

V0 = [
    {"id": 0, "timestamp": "t", "source": "user", "message": "ask Carol about login", "action": "message",
     "args": {"content": "ask Carol about login", "image_urls": None, "wait_for_response": False}},
    {"id": 1, "timestamp": "t", "source": "agent", "message": "Running ls", "action": "run",
     "args": {"command": "ls /w/proj", "thought": "list files first", "blocking": False},
     "tool_call_metadata": {"function_name": "execute_bash", "tool_call_id": "c1"}},
    {"id": 2, "timestamp": "t", "source": "agent", "message": "Command finished", "observation": "run",
     "content": "a.py", "extras": {"command": "ls /w/proj", "metadata": {"exit_code": 0}}, "cause": 1},
    {"id": 3, "timestamp": "t", "source": "agent", "message": "Done, fixed it", "action": "message",
     "args": {"content": "Done, fixed it", "wait_for_response": True}},
]
SDK = [
    {"kind": "SystemPromptEvent", "id": "e0", "source": "agent", "system_prompt": {"type": "text", "text": "sys"}},
    {"kind": "MessageEvent", "id": "e1", "source": "user", "llm_message": {
        "role": "user", "content": [{"type": "text", "text": "tell Dave the plan"}]}},
    {"kind": "ActionEvent", "id": "e2", "source": "agent", "thought": [{"type": "text", "text": "I should read"}],
     "reasoning_content": "deep reason", "thinking_blocks": [{"type": "thinking", "thinking": "tb", "signature": "SIG"}],
     "action": {"kind": "FileEditorAction", "path": "/w/b.py"}, "tool_name": "file_editor", "tool_call_id": "c2",
     "tool_call": {"id": "c2", "name": "file_editor", "arguments": "{\"path\": \"/w/b.py\"}"}},
    {"kind": "ObservationEvent", "id": "e3", "source": "environment", "tool_name": "file_editor",
     "observation": {"kind": "FileEditorObservation", "content": [{"type": "text", "text": "print(2)"}]}},
    {"kind": "MessageEvent", "id": "e4", "source": "agent", "llm_message": {
        "role": "assistant", "content": [{"type": "text", "text": "All good"}]}},
    {"kind": "AgentErrorEvent", "id": "e5", "source": "agent", "error": "boom", "tool_name": "x", "tool_call_id": "c"},
    {"kind": "Condensation", "id": "e6", "summary": "summary so far"},
]


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(obj if isinstance(obj, str) else json.dumps(obj))


class OpenhandsReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        oh = os.path.join(self.home, ".openhands")
        for i, e in enumerate(V0):
            _write(os.path.join(oh, "sessions", "s1", "events", "%d.json" % i), e)
        _write(os.path.join(oh, "sessions", "s1", "metadata.json"), {"title": "Fix login"})
        _write(os.path.join(oh, "sessions", "s1", "init.json"), {"git_provider_tokens": "x"})
        _write(os.path.join(oh, "sessions", "s1", "agent_state.pkl"), "PKL")
        _write(os.path.join(oh, "users", "u1", "conversations", "s2", "events", "0.json"), V0[0])
        for i, e in enumerate(SDK):
            _write(os.path.join(oh, "conversations", "c1", "events", "event-%05d-%s.json" % (i, e["id"])), e)
        _write(os.path.join(oh, "conversations", "c1", "base_state.json"),
               {"id": "c1", "agent": {"llm": {"model": "m", "api_key": "sk-SECRET"}}})
        _write(os.path.join(oh, "v1", "events", "c2", "20250101000000_MessageEvent_ab12"), SDK[1])
        _write(os.path.join(oh, "settings.json"), {"llm_api_key": "sk-x"})
        _write(os.path.join(oh, "secrets.json"), {})
        _write(os.path.join(oh, "agent_settings.json"), {})
        con = sqlite3.connect(os.path.join(oh, "openhands.db"))
        con.execute("CREATE TABLE conversation_metadata (conversation_id TEXT, title TEXT)")
        con.execute("INSERT INTO conversation_metadata VALUES ('c2', 'Fix login')")
        con.execute("CREATE TABLE app_conversation_start_task (id TEXT, request TEXT)")
        con.execute("INSERT INTO app_conversation_start_task VALUES ('t1', ?)", (json.dumps(
            {"initial_message": {"role": "user", "content": [{"type": "text", "text": "hi from Erin"}]},
             "secrets": {"GH": "ghp_x"}}),))
        con.commit()
        con.close()
        self.reader = OpenhandsReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def kinds(self, recs):
        k = {}
        for rec in recs:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        return k

    def test_sources(self):
        rels = sorted(s.rel for s in self.reader.sources())
        self.assertIn(".openhands/openhands.db", rels)
        self.assertIn(".openhands/sessions/s1/events/0.json", rels)
        self.assertIn(".openhands/sessions/s1/metadata.json", rels)
        self.assertIn(".openhands/users/u1/conversations/s2/events/0.json", rels)
        self.assertIn(".openhands/conversations/c1/base_state.json", rels)
        self.assertIn(".openhands/conversations/c1/events/event-00001-e1.json", rels)
        self.assertIn(".openhands/v1/events/c2/20250101000000_MessageEvent_ab12", rels)
        for bad in ("init.json", "settings.json", "secrets.json", "agent_settings.json", ".pkl"):
            self.assertFalse(any(r.endswith(bad) for r in rels), bad)
        self.assertEqual(len(rels), 1 + 4 + 1 + 1 + len(SDK) + 1 + 1)

    def test_records(self):
        srcs = {s.rel: s for s in self.reader.sources()}
        recs = list(self.reader.records(srcs[".openhands/sessions/s1/events/1.json"]))
        self.assertEqual(recs, [V0[1]])
        db = list(self.reader.records(srcs[".openhands/openhands.db"]))
        self.assertEqual([r["table"] for r in db], ["conversation_metadata", "app_conversation_start_task"])
        self.assertEqual(db[1]["row"]["request"]["initial_message"]["role"], "user")
        base = self.reader.structural(next(self.reader.records(srcs[".openhands/conversations/c1/base_state.json"])))
        self.assertEqual(base["agent"]["llm"]["api_key"], "")

    def test_texts_v0(self):
        k = self.kinds(V0)
        self.assertEqual(k["ask Carol about login"], {"human"})
        self.assertEqual(k["list files first"], {"thinking"})
        self.assertEqual(k["ls /w/proj"], {"tool_input", "tool_result"})
        self.assertEqual(k["execute_bash"], {"tool_input"})
        self.assertEqual(k["a.py"], {"tool_result"})
        self.assertEqual(k["Done, fixed it"], {"assistant"})
        self.assertEqual(k["command"], {"other"})

    def test_texts_sdk(self):
        k = self.kinds(SDK)
        self.assertEqual(k["tell Dave the plan"], {"human"})
        self.assertEqual(k["I should read"], {"thinking"})
        self.assertEqual(k["deep reason"], {"thinking"})
        self.assertEqual(k["tb"], {"thinking"})
        self.assertNotIn("SIG", k)
        self.assertEqual(k["/w/b.py"], {"tool_input"})
        self.assertEqual(k["print(2)"], {"tool_result"})
        self.assertEqual(k["All good"], {"assistant"})
        self.assertEqual(k["boom"], {"tool_result"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["sys"], {"other"})
        self.assertEqual(k["llm_message"], {"other"})

    def test_texts_db(self):
        src = next(s for s in self.reader.sources() if s.rel.endswith(".db"))
        k = self.kinds(self.reader.records(src))
        self.assertEqual(k["hi from Erin"], {"human"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertNotIn("ghp_x", k)

    def test_all_strings_yielded(self):
        from mt.readers.base import leaves
        for rec in V0 + SDK:
            s = self.reader.structural(rec)
            self.assertEqual(sorted(t for _, t in self.reader.texts(s)), sorted(leaves(s)))

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(OpenhandsReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".openhands"))
            self.assertEqual(list(OpenhandsReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import openhands
        self.assertIs(openhands.READER, OpenhandsReader)


if __name__ == "__main__":
    unittest.main()
