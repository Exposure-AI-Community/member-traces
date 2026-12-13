import json
import os
import tempfile
import unittest
from collections import Counter
from unittest import mock

from mt.readers.base import leaves
from mt.readers.qwen import QwenCodeReader

BASE = {"parentUuid": None, "sessionId": "s1", "timestamp": "t", "cwd": "/home/alice/proj", "version": "0.29.10"}
USER = dict(BASE, uuid="u1", type="user", message={"role": "user", "parts": [{"text": "I am Alice"}]},
            systemPayload={"displayText": "I am Alice (typed)", "hookContext": ""})
ASSIST = dict(BASE, uuid="u2", type="assistant", model="qwen3-coder",
              message={"role": "model", "parts": [{"text": "pondering Alice", "thought": True},
                                                  {"text": "Hi Alice"},
                                                  {"functionCall": {"id": "c1", "name": "read_file",
                                                                    "args": {"path": "/home/alice/a.txt"}}}]},
              usageMetadata={"promptTokenCount": 10})
TOOL = dict(BASE, uuid="u3", type="tool_result",
            message={"role": "user", "parts": [{"functionResponse": {"id": "c1", "name": "read_file",
                                                                     "response": {"output": "secret file"}}}]},
            toolCallResult={"callId": "c1", "status": "success", "resultDisplay": "secret display",
                            "responseParts": [{"text": "secret part"}]})
SLASH = dict(BASE, uuid="u4", type="system", subtype="slash_command",
             systemPayload={"phase": "invocation", "rawCommand": "/rename Alice work"})
COMPRESS = dict(BASE, uuid="u5", type="system", subtype="chat_compression",
                systemPayload={"info": {"originalTokenCount": 9},
                               "compressedHistory": [{"role": "user", "parts": [{"text": "summary ask"}]},
                                                     {"role": "model", "parts": [{"text": "summary reply"}]}]})
NOTIFY = dict(BASE, uuid="u6", type="user", subtype="notification", provenance="system",
              message={"role": "user", "parts": [{"text": "background done"}]})


class QwenReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        q = os.path.join(self.home, ".qwen")
        proj = os.path.join(q, "projects", "-home-alice-proj")
        os.makedirs(os.path.join(proj, "chats", "archive"))
        os.makedirs(os.path.join(proj, "subagents", "s1"))
        with open(os.path.join(proj, "chats", "s1.jsonl"), "w") as fh:
            for r in (USER, ASSIST, TOOL, SLASH, COMPRESS, NOTIFY):
                fh.write(json.dumps(r) + "\n")
        with open(os.path.join(proj, "chats", "s1.title.json"), "w") as fh:
            json.dump({"title": "Alice title", "source": "auto"}, fh)
        with open(os.path.join(proj, "chats", "archive", "s0.jsonl"), "w") as fh:
            fh.write(json.dumps(USER) + "\n")
        with open(os.path.join(proj, "subagents", "s1", "agent-x.jsonl"), "w") as fh:
            fh.write(json.dumps(dict(ASSIST, isSidechain=True, agentId="x")) + "\n")
        with open(os.path.join(proj, "subagents", "s1", "agent-x.meta.json"), "w") as fh:
            json.dump({"agentType": "explore", "description": "look at Alice"}, fh)
        old = os.path.join(q, "tmp", "abc123")
        os.makedirs(os.path.join(old, "chats"))
        os.makedirs(os.path.join(old, "checkpoints"))
        with open(os.path.join(old, "chats", "session-2025-08-01T10-00-aaaa.json"), "w") as fh:
            json.dump({"sessionId": "s0", "projectHash": "abc123", "messages": [
                {"id": "m1", "timestamp": "t", "type": "user", "content": "old ask"},
                {"id": "m2", "timestamp": "t", "type": "gemini", "content": "old reply",
                 "thoughts": [{"subject": "s", "description": "old thought"}]}]}, fh)
        with open(os.path.join(old, "logs.json"), "w") as fh:
            json.dump([{"sessionId": "s", "messageId": 0, "type": "user", "message": "typed by Alice",
                        "timestamp": "t"}], fh)
        with open(os.path.join(old, "checkpoint-tag.json"), "w") as fh:
            json.dump([{"role": "user", "parts": [{"text": "saved ask"}]}], fh)
        self.r = QwenCodeReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources(self):
        self.assertEqual(sorted(s.rel for s in self.r.sources()), [
            "projects/-home-alice-proj/chats/archive/s0.jsonl",
            "projects/-home-alice-proj/chats/s1.jsonl",
            "projects/-home-alice-proj/chats/s1.title.json",
            "projects/-home-alice-proj/subagents/s1/agent-x.jsonl",
            "projects/-home-alice-proj/subagents/s1/agent-x.meta.json",
            "tmp/abc123/chats/session-2025-08-01T10-00-aaaa.json",
            "tmp/abc123/checkpoint-tag.json",
            "tmp/abc123/logs.json"])

    def test_missing(self):
        self.assertEqual(list(QwenCodeReader(os.path.join(self.home, "none")).sources()), [])

    def test_env_ignored_for_fixture_home(self):
        with mock.patch.dict(os.environ, {"QWEN_RUNTIME_DIR": os.path.join(self.home, "elsewhere"),
                                          "QWEN_HOME": os.path.join(self.home, "elsewhere")}):
            self.assertEqual(len(list(self.r.sources())), 8)

    def test_env_honoured_for_real_home(self):
        rt = os.path.join(self.home, "rt")
        os.makedirs(os.path.join(rt, "projects", "p", "chats"))
        with open(os.path.join(rt, "projects", "p", "chats", "s9.jsonl"), "w") as fh:
            fh.write(json.dumps(USER) + "\n")
        with mock.patch.dict(os.environ, {"QWEN_RUNTIME_DIR": rt, "HOME": self.home}), \
                mock.patch("os.path.expanduser", lambda p: self.home if p == "~" else p):
            rels = [s.rel for s in self.r.sources()]
        self.assertIn("QWEN_RUNTIME_DIR/projects/p/chats/s9.jsonl", rels)

    def test_runtime_output_dir_setting(self):
        with open(os.path.join(self.home, ".qwen", "settings.json"), "w") as fh:
            json.dump({"advanced": {"runtimeOutputDir": "~/out"}}, fh)
        os.makedirs(os.path.join(self.home, "out", "projects", "p", "chats"))
        with open(os.path.join(self.home, "out", "projects", "p", "chats", "s8.jsonl"), "w") as fh:
            fh.write(json.dumps(USER) + "\n")
        self.assertIn("runtimeOutputDir/projects/p/chats/s8.jsonl", [s.rel for s in self.r.sources()])

    def test_kinds(self):
        kinds = {}
        n = 0
        for s in self.r.sources():
            for rec in self.r.records(s):
                n += 1
                rec = self.r.structural(rec)
                t = list(self.r.texts(rec))
                self.assertEqual(Counter(leaves(rec)), Counter(x for _, x in t), rec)
                for k, x in t:
                    kinds.setdefault(x, set()).add(k)
        self.assertEqual(n, 1 + 6 + 1 + 1 + 1 + 3 + 1 + 1)
        self.assertEqual(kinds["I am Alice"], {"human"})
        self.assertEqual(kinds["I am Alice (typed)"], {"human"})
        self.assertEqual(kinds["pondering Alice"], {"thinking"})
        self.assertEqual(kinds["Hi Alice"], {"assistant"})
        self.assertEqual(kinds["/home/alice/a.txt"], {"tool_input"})
        self.assertEqual(kinds["secret file"], {"tool_result"})
        self.assertEqual(kinds["secret display"], {"tool_result"})
        self.assertEqual(kinds["secret part"], {"tool_result"})
        self.assertEqual(kinds["/rename Alice work"], {"human"})
        self.assertEqual(kinds["summary ask"], {"human"})
        self.assertEqual(kinds["summary reply"], {"assistant"})
        self.assertEqual(kinds["background done"], {"other"})
        self.assertEqual(kinds["Alice title"], {"other"})
        self.assertEqual(kinds["look at Alice"], {"other"})
        self.assertEqual(kinds["old ask"], {"human"})
        self.assertEqual(kinds["old reply"], {"assistant"})
        self.assertEqual(kinds["old thought"], {"thinking"})
        self.assertEqual(kinds["typed by Alice"], {"human"})
        self.assertEqual(kinds["saved ask"], {"human"})
        self.assertEqual(kinds["/home/alice/proj"], {"other"})


if __name__ == "__main__":
    unittest.main()
