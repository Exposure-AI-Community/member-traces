import json
import os
import tempfile
import unittest
from unittest import mock

from mt.readers.continue_dev import ContinueReader

SESSION = {
    "sessionId": "s1",
    "title": "Fix login",
    "workspaceDirectory": "file:///w/proj",
    "mode": "agent",
    "history": [
        {"message": {"role": "user", "content": [{"type": "text", "text": "ask Carol about the bug"},
                                                  {"type": "imageUrl", "imageUrl": {"url": "https://x/i.png"}}]},
         "contextItems": [{"content": "def login(): pass", "name": "auth.py", "description": "/w/proj/auth.py",
                           "id": {"providerTitle": "file", "itemId": "i1"}}],
         "editorState": {"type": "doc", "content": [{"type": "paragraph", "content": [
             {"type": "text", "text": "ask Carol about the bug"},
             {"type": "mention", "attrs": {"label": "auth.py"}}]}]}},
        {"message": {"role": "thinking", "content": "plan it", "signature": "SIG", "redactedThinking": "RED"}},
        {"message": {"role": "assistant", "content": "Reading the file",
                     "toolCalls": [{"id": "c1", "type": "function",
                                    "function": {"name": "read_file", "arguments": "{\"filepath\": \"/w/proj/a.py\"}"}}]},
         "toolCallStates": [{"toolCallId": "c1", "status": "done",
                             "toolCall": {"id": "c1", "type": "function",
                                          "function": {"name": "read_file", "arguments": "ARGS"}},
                             "parsedArgs": {"filepath": "/w/proj/b.py"},
                             "output": [{"content": "print(1)", "name": "a.py", "description": "out"}]}],
         "reasoning": {"active": False, "text": "deep thought", "startAt": 1},
         "promptLogs": [{"modelTitle": "m", "modelProvider": "p", "prompt": "SYSTEM + all", "completion": "done it"}],
         "contextItems": []},
        {"message": {"role": "tool", "content": "file contents here", "toolCallId": "c1"}, "contextItems": []},
        {"message": {"role": "user", "content": "plain string"}, "contextItems": [], "editorState": "plain string",
         "conversationSummary": "summary so far"},
    ],
}


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class ContinueReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        d = os.path.join(self.home, ".continue", "sessions")
        _write(os.path.join(d, "s1.json"), json.dumps(SESSION, indent=2))
        _write(os.path.join(d, "s0.json"), json.dumps({"history": {"timeline": [{"step": {"name": "old"}}]}}))
        _write(os.path.join(d, "broken.json"), "{not json")
        _write(os.path.join(d, "sessions.json"), json.dumps([{"sessionId": "s1", "title": "Fix login"}]))
        _write(os.path.join(self.home, ".continue", "config.yaml"), "models: []")
        _write(os.path.join(self.home, ".continue", "dev_data", "0.2.0", "chatInteraction.jsonl"), "{}\n")
        self.reader = ContinueReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        srcs = list(self.reader.sources())
        self.assertEqual([s.rel for s in srcs], [
            ".continue/sessions/broken.json",
            ".continue/sessions/s0.json",
            ".continue/sessions/s1.json",
        ])
        self.assertTrue(all(s.agent == "continue" and os.path.isfile(s.path) for s in srcs))

    def test_records(self):
        srcs = {s.rel.split("/")[-1]: s for s in self.reader.sources()}
        recs = list(self.reader.records(srcs["s1.json"]))
        self.assertEqual(recs[0]["type"], "session")
        self.assertEqual(recs[0]["title"], "Fix login")
        self.assertNotIn("history", recs[0])
        self.assertEqual([r["index"] for r in recs[1:]], list(range(len(SESSION["history"]))))
        self.assertEqual(recs[1]["item"], SESSION["history"][0])
        old = list(self.reader.records(srcs["s0.json"]))
        self.assertEqual(len(old), 1)
        self.assertIn("history", old[0])
        self.assertEqual(list(self.reader.records(srcs["broken.json"])), [{"_unparsed": "{not json"}])

    def _kinds(self):
        k = {}
        src = next(s for s in self.reader.sources() if s.rel.endswith("s1.json"))
        for rec in self.reader.records(src):
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        return k

    def test_texts(self):
        k = self._kinds()
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["plain string"], {"human"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k["deep thought"], {"thinking"})
        self.assertEqual(k['{"filepath": "/w/proj/a.py"}'], {"tool_input"})
        self.assertEqual(k["ARGS"], {"tool_input"})
        self.assertEqual(k["/w/proj/b.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["file contents here"], {"tool_result"})
        self.assertEqual(k["def login(): pass"], {"tool_result"})
        self.assertEqual(k["done it"], {"assistant"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["SYSTEM + all"], {"other"})
        self.assertEqual(k["file:///w/proj"], {"other"})
        self.assertEqual(k["auth.py"], {"other"})
        self.assertEqual(k["https://x/i.png"], {"other"})
        self.assertEqual(k["filepath"], {"other"})
        self.assertEqual(k["read_file"], {"other"})
        self.assertNotIn("SIG", k)
        self.assertNotIn("RED", k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_every_string_yielded(self):
        from mt.readers.base import leaves
        src = next(s for s in self.reader.sources() if s.rel.endswith("s1.json"))
        for rec in self.reader.records(src):
            rec = self.reader.structural(rec)
            self.assertEqual(sorted(t for _, t in self.reader.texts(rec)), sorted(leaves(rec)))

    def test_env_override_only_for_real_home(self):
        with tempfile.TemporaryDirectory() as alt:
            _write(os.path.join(alt, "sessions", "x.json"), json.dumps(SESSION))
            with mock.patch.dict(os.environ, {"CONTINUE_GLOBAL_DIR": alt}):
                self.assertEqual(len(list(self.reader.sources())), 3)
                with mock.patch("os.path.expanduser", return_value=self.home):
                    self.assertEqual([s.path for s in self.reader.sources()],
                                     [os.path.join(alt, "sessions", "x.json")])

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(ContinueReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".continue"))
            self.assertEqual(list(ContinueReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import continue_dev
        self.assertIs(continue_dev.READER, ContinueReader)


if __name__ == "__main__":
    unittest.main()
