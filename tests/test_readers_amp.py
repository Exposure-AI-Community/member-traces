import json
import os
import tempfile
import unittest

from mt.readers.amp import AmpReader

THREAD = {
    "v": 7, "id": "T-1111", "created": 1, "title": "Fix login", "agentMode": "smart",
    "env": {"initial": {"trees": [{"displayName": "proj", "uri": "file:///w/proj"}], "platform": {"os": "linux"}}},
    "draft": {"content": [{"type": "text", "text": "half typed note"}]},
    "queuedMessages": [{"id": "queued-1", "queuedMessage": {
        "content": [{"type": "text", "text": "then ping Dave"}]}}],
    "messages": [
        {"role": "user", "messageId": 0, "content": [{"type": "text", "text": "ask Carol about the bug"}],
         "fileMentions": {"files": [{"uri": "file:///w/proj/b.py", "content": "secret = 1"}]},
         "userState": {"currentlyVisibleFiles": ["file:///w/proj/b.py"]}},
        {"role": "assistant", "messageId": 1, "content": [
            {"type": "thinking", "thinking": "plan it", "signature": "SIG"},
            {"type": "redacted_thinking", "data": "ENCRYPTED"},
            {"type": "text", "text": "Reading the file"},
            {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"path": "/w/proj/a.py"}}],
         "state": {"type": "complete", "stopReason": "tool_use"}},
        {"role": "user", "messageId": 2, "content": [
            {"type": "tool_result", "toolUseID": "toolu_1", "run": {"status": "done", "result": "print(1)"}}]},
        {"role": "info", "messageId": 3, "content": [
            {"type": "manual_bash_invocation", "args": {"cmd": "ls ~/carol"},
             "toolRun": {"status": "done", "result": {"output": "notes.txt"}}, "hidden": False}]},
        {"role": "info", "messageId": 4, "content": [
            {"type": "summary", "summary": {"type": "message", "summary": "summary so far"}}]},
    ],
}


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class AmpReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        d = os.path.join(self.home, ".local", "share", "amp")
        _write(os.path.join(d, "threads", "T-1111.json"), json.dumps(THREAD, indent=2))
        _write(os.path.join(d, "threads", "T-2222.json"), "{not json")
        _write(os.path.join(d, "threads", "T-1111.json.amptmp"), "{}")
        _write(os.path.join(d, "threads-development", "T-3333.json"), "{}")
        _write(os.path.join(d, "history.jsonl"),
               json.dumps({"text": "deploy for Erin", "cwd": "/w/proj"}) + "\n" + json.dumps("old bare prompt") + "\n\n")
        _write(os.path.join(d, "history.json"), json.dumps(["legacy prompt"]))
        _write(os.path.join(d, "secrets.json"), '{"apiKey": "x"}')
        self.reader = AmpReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def _src(self, suffix):
        return next(s for s in self.reader.sources() if s.rel.endswith(suffix))

    def test_sources(self):
        srcs = list(self.reader.sources())
        self.assertEqual(sorted(s.rel for s in srcs), [
            ".local/share/amp/history.json",
            ".local/share/amp/history.jsonl",
            ".local/share/amp/threads/T-1111.json",
            ".local/share/amp/threads/T-2222.json",
        ])
        self.assertTrue(all(s.agent == "amp" and os.path.isfile(s.path) for s in srcs))

    def test_records(self):
        recs = list(self.reader.records(self._src("T-1111.json")))
        self.assertNotIn("messages", recs[0])
        self.assertEqual(recs[0]["id"], "T-1111")
        self.assertEqual([r["role"] for r in recs[1:]], ["user", "assistant", "user", "info", "info"])
        bad = list(self.reader.records(self._src("T-2222.json")))
        self.assertEqual(bad, [{"_unparsed": "{not json"}])
        hist = list(self.reader.records(self._src("history.jsonl")))
        self.assertEqual(hist, [{"text": "deploy for Erin", "cwd": "/w/proj"}, {"text": "old bare prompt"}])
        self.assertEqual(list(self.reader.records(self._src("history.json"))), [{"text": "legacy prompt"}])

    def _kinds(self, recs):
        k = {}
        for rec in recs:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        return k

    def test_texts(self):
        k = self._kinds(self.reader.records(self._src("T-1111.json")))
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["half typed note"], {"human"})
        self.assertEqual(k["then ping Dave"], {"human"})
        self.assertEqual(k["ls ~/carol"], {"human"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k["/w/proj/a.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["notes.txt"], {"tool_result"})
        self.assertEqual(k["secret = 1"], {"tool_result"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertEqual(k["file:///w/proj"], {"other"})
        self.assertEqual(k["path"], {"other"})
        self.assertNotIn("SIG", k)
        self.assertNotIn("ENCRYPTED", k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_every_string_yielded(self):
        from mt.readers.base import leaves
        for rec in self.reader.records(self._src("T-1111.json")):
            rec = self.reader.structural(rec)
            got = sorted(t for _, t in self.reader.texts(rec))
            self.assertEqual(got, sorted(leaves(rec)))

    def test_history_texts(self):
        k = self._kinds(self.reader.records(self._src("history.jsonl")))
        self.assertEqual(k["deploy for Erin"], {"human"})
        self.assertEqual(k["old bare prompt"], {"human"})
        self.assertEqual(k["/w/proj"], {"other"})
        self.assertEqual(k["cwd"], {"other"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(AmpReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".local", "share", "amp"))
            self.assertEqual(list(AmpReader(empty).sources()), [])

    def test_registered(self):
        from mt.readers import amp
        self.assertIs(amp.READER, AmpReader)


if __name__ == "__main__":
    unittest.main()
