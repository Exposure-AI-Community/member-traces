import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from mt.readers import zed
from mt.readers.zed import ZedReader

THREAD = {
    "version": "0.3.0",
    "title": "Fix login",
    "updated_at": "2026-12-01T00:00:00Z",
    "messages": [
        {"User": {"id": "u1", "content": [
            {"Text": "ask Carol about the bug"},
            {"Mention": {"uri": {"File": {"abs_path": "/w/proj/a.py"}}, "content": "attached file body"}}]}},
        {"Agent": {
            "content": [
                {"Thinking": {"text": "plan it", "signature": "SIG"}},
                {"Text": "Reading the file"},
                {"RedactedThinking": "REDACTEDBLOB"},
                {"ToolUse": {"id": "c1", "name": "read_file", "raw_input": "{\"path\":\"a.py\"}",
                             "input": {"path": "src/a.py"}, "is_input_complete": True,
                             "thought_signature": "TSIG"}}],
            "tool_results": {"c1": {"tool_use_id": "c1", "tool_name": "read_file", "is_error": False,
                                    "content": [{"Text": "print(1)"}], "output": {"lines": "raw output"}}},
            "reasoning_details": None}},
        "Resume",
        {"Compaction": {"Summary": "summary so far"}},
    ],
    "draft_prompt": [{"type": "text", "text": "half typed prompt"}],
    "detailed_summary": "a detailed summary",
    "initial_project_snapshot": {"worktree_snapshots": [{"worktree_path": "/w/proj"}]},
}

LEGACY = {
    "version": "0.2.0",
    "summary": "Old thread",
    "updated_at": "2025-05-01T00:00:00Z",
    "messages": [
        {"id": 0, "role": "user", "segments": [{"type": "text", "text": "legacy question"}],
         "context": "legacy attached context", "tool_uses": [], "tool_results": []},
        {"id": 1, "role": "assistant",
         "segments": [{"type": "thinking", "text": "legacy thought"}, {"type": "text", "text": "legacy answer"}],
         "tool_uses": [{"id": "t1", "name": "grep", "input": {"regex": "needle"}}],
         "tool_results": [{"tool_use_id": "t1", "is_error": False, "content": "legacy hit", "output": None}]},
    ],
}

TEXT_THREAD = {
    "id": "tt1", "zed": "context", "version": "0.4.0", "summary": "Text thread",
    "text": "hello from Dave\nhi Dave, here is help\n",
    "messages": [
        {"id": {"replica_id": 0, "value": 0}, "start": 0,
         "metadata": {"role": "user", "status": "Done", "timestamp": {"replica_id": 0, "value": 0}}},
        {"id": {"replica_id": 0, "value": 1}, "start": 16,
         "metadata": {"role": "assistant", "status": "Done", "timestamp": {"replica_id": 0, "value": 1}}},
    ],
    "slash_command_output_sections": [], "thought_process_output_sections": [],
}

OLD_TEXT_THREAD = {
    "id": None, "zed": "context", "version": "0.1.0", "summary": "Older", "text": "q?\nanswer\n",
    "messages": [{"id": 0, "start": 0}, {"id": 1, "start": 3}],
    "message_metadata": {"0": {"role": "user", "status": "Done"}, "1": {"role": "assistant", "status": "Done"}},
    "summary_x": 1,
}


def _compress(raw: bytes):
    try:
        from compression import zstd as z
        return z.compress(raw)
    except ImportError:
        pass
    exe = shutil.which("zstd")
    if exe:
        return subprocess.run([exe, "-q", "-c"], input=raw, stdout=subprocess.PIPE, check=True).stdout
    return None


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _make_db(path, zrow):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, summary TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "data_type TEXT NOT NULL, data BLOB NOT NULL, parent_id TEXT, folder_paths TEXT, "
                "folder_paths_order TEXT, created_at TEXT)")
    con.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)",
                ("legacy", "Old thread", "2025-05-01", "json", json.dumps(LEGACY).encode(), None, None, None,
                 "2025-05-01"))
    if zrow is not None:
        con.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)",
                    ("z1", "Fix login", "2026-12-01", "zstd", zrow, None, "/w/proj\n/w/lib", "0,1", "2026-12-01"))
    con.commit()
    con.close()


class ZedReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.zdata = _compress(json.dumps(THREAD).encode())
        _make_db(os.path.join(self.home, ".local", "share", "zed", "threads", "threads.db"), self.zdata)
        _make_db(os.path.join(self.home, "Library", "Application Support", "Zed", "threads", "threads.db"), None)
        _write(os.path.join(self.home, ".local", "share", "zed", "conversations", "Text thread - 1.zed.json"),
               json.dumps(TEXT_THREAD))
        _write(os.path.join(self.home, ".config", "zed", "conversations", "Older - 1.zed.json"),
               json.dumps(OLD_TEXT_THREAD))
        _write(os.path.join(self.home, ".config", "zed", "settings.json"), "{}")
        self.reader = ZedReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def _src(self, suffix):
        return next(s for s in self.reader.sources() if s.rel.endswith(suffix))

    def test_sources(self):
        srcs = list(self.reader.sources())
        self.assertEqual(sorted(s.rel for s in srcs), [
            ".config/zed/conversations/Older - 1.zed.json",
            ".local/share/zed/conversations/Text thread - 1.zed.json",
            ".local/share/zed/threads/threads.db",
            "Library/Application Support/Zed/threads/threads.db",
        ])
        self.assertTrue(all(s.agent == "zed" and os.path.isfile(s.path) for s in srcs))

    def test_records_db(self):
        if self.zdata is None:
            self.skipTest("no zstd compressor")
        recs = list(self.reader.records(self._src(".local/share/zed/threads/threads.db")))
        by_id = {r["id"]: r for r in recs}
        self.assertEqual(set(by_id), {"legacy", "z1"})
        self.assertEqual(by_id["z1"]["thread"], THREAD)
        self.assertEqual(by_id["z1"]["cwd"], "/w/proj")
        self.assertEqual(by_id["legacy"]["thread"], LEGACY)
        self.assertNotIn("data", by_id["z1"])
        json.dumps(recs)

    def test_no_decompressor(self):
        if self.zdata is None:
            self.skipTest("no zstd compressor")
        with mock.patch.object(zed, "_decompressor", return_value=None):
            recs = list(self.reader.records(self._src(".local/share/zed/threads/threads.db")))
        by_id = {r["id"]: r for r in recs}
        self.assertIsNone(by_id["z1"]["thread"])
        self.assertEqual(by_id["z1"]["_undecoded"]["reason"], "no zstd decompressor")
        self.assertEqual(by_id["legacy"]["thread"], LEGACY)

    def test_cli_decompressor(self):
        if self.zdata is None or not shutil.which("zstd"):
            self.skipTest("no zstd CLI")
        import builtins
        real = builtins.__import__

        def no_libs(name, *a, **k):
            if name in ("compression", "zstandard"):
                raise ImportError(name)
            return real(name, *a, **k)
        with mock.patch("builtins.__import__", no_libs):
            inflate = zed._decompressor()
        self.assertEqual(json.loads(inflate(self.zdata)), THREAD)

    def test_corrupt_db(self):
        p = os.path.join(self.home, "AppData", "Local", "Zed", "threads", "threads.db")
        _write(p, "not a database at all" * 50)
        recs = list(self.reader.records(self._src("AppData/Local/Zed/threads/threads.db")))
        self.assertTrue(all("error" in r for r in recs))

    def _kinds(self, recs):
        k = {}
        for rec in recs:
            for kind, text in self.reader.texts(self.reader.structural(rec)):
                k.setdefault(text, set()).add(kind)
        return k

    def test_texts_threads(self):
        if self.zdata is None:
            self.skipTest("no zstd compressor")
        k = self._kinds(self.reader.records(self._src(".local/share/zed/threads/threads.db")))
        self.assertEqual(k["ask Carol about the bug"], {"human"})
        self.assertEqual(k["half typed prompt"], {"human"})
        self.assertEqual(k["attached file body"], {"tool_result"})
        self.assertEqual(k["Reading the file"], {"assistant"})
        self.assertEqual(k["plan it"], {"thinking"})
        self.assertEqual(k['{"path":"a.py"}'], {"tool_input"})
        self.assertEqual(k["src/a.py"], {"tool_input"})
        self.assertEqual(k["print(1)"], {"tool_result"})
        self.assertEqual(k["raw output"], {"tool_result"})
        self.assertEqual(k["summary so far"], {"assistant"})
        self.assertEqual(k["a detailed summary"], {"assistant"})
        self.assertEqual(k["/w/proj"], {"other"})
        self.assertEqual(k["Fix login"], {"other"})
        self.assertEqual(k["Text"], {"other"})
        self.assertEqual(k["path"], {"other"})
        # legacy row
        self.assertEqual(k["legacy question"], {"human"})
        self.assertEqual(k["legacy attached context"], {"tool_result"})
        self.assertEqual(k["legacy thought"], {"thinking"})
        self.assertEqual(k["legacy answer"], {"assistant"})
        self.assertEqual(k["needle"], {"tool_input"})
        self.assertEqual(k["legacy hit"], {"tool_result"})
        for opaque in ("SIG", "TSIG", "REDACTEDBLOB"):
            self.assertNotIn(opaque, k)
        for kinds in k.values():
            self.assertTrue(kinds <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_texts_each_string_once(self):
        if self.zdata is None:
            self.skipTest("no zstd compressor")
        from mt.readers.base import leaves
        for rec in self.reader.records(self._src(".local/share/zed/threads/threads.db")):
            rec = self.reader.structural(rec)
            self.assertEqual(sorted(t for _, t in self.reader.texts(rec)), sorted(leaves(rec)))

    def test_text_threads(self):
        recs = list(self.reader.records(self._src("Text thread - 1.zed.json")))
        self.assertEqual(len(recs), 1)
        self.assertEqual("".join(m["text"] for m in recs[0]["messages"]), TEXT_THREAD["text"])
        k = self._kinds(recs)
        self.assertEqual(k["hello from Dave\n"], {"human"})
        self.assertEqual(k["hi Dave, here is help\n"], {"assistant"})
        self.assertEqual(k["Text thread"], {"other"})
        old = self._kinds(self.reader.records(self._src("Older - 1.zed.json")))
        self.assertEqual(old["q?\n"], {"human"})
        self.assertEqual(old["answer\n"], {"assistant"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(ZedReader(empty).sources()), [])
            os.makedirs(os.path.join(empty, ".local", "share", "zed", "threads"))
            os.makedirs(os.path.join(empty, ".config", "zed", "conversations"))
            self.assertEqual(list(ZedReader(empty).sources()), [])

    def test_registered(self):
        self.assertIs(zed.READER, ZedReader)
        from mt.readers import all_readers
        self.assertIn("zed", [r.name for r in all_readers(self.home)])


if __name__ == "__main__":
    unittest.main()
