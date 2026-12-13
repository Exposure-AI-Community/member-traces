import os
import tempfile
import unittest

from mt.readers.aider import AiderReader

CHAT = """
# aider chat started at 2026-12-01 10:00:00

> Aider v0.86.1
> Main model: sonnet

#### ask Carol about the bug
#### second line

Sure, here is the fix.

```python
print(1)
```

> Applied edit to a.py
> Commit abc123 fix

# aider chat started at 2026-12-02 09:00:00

#### <blank>
"""

INPUT = """
# 2026-12-01 10:00:01.123456
+ask Carol about the bug
+second line

# 2026-12-01 10:05:00.000001
+/add a.py
"""

LLM = """TO LLM 2026-12-01T10:00:02
-------
SYSTEM Act as an expert.
SYSTEM
-------
USER ask Carol about the bug
USER second line
LLM RESPONSE 2026-12-01T10:00:09
ASSISTANT Sure, here is the fix.
"""


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class AiderReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        p = os.path.join(self.home, "code", "proj")
        _write(os.path.join(p, ".aider.chat.history.md"), CHAT)
        _write(os.path.join(p, ".aider.input.history"), INPUT)
        _write(os.path.join(p, ".aider.llm.history"), LLM)
        _write(os.path.join(p, "node_modules", "x", ".aider.chat.history.md"), CHAT)
        _write(os.path.join(self.home, ".cache", "y", ".aider.chat.history.md"), CHAT)
        _write(os.path.join(self.home, *"abcdefgh", ".aider.chat.history.md"), CHAT)
        _write(os.path.join(self.home, "a", ".aider.chat.history.md"), CHAT)

    def tearDown(self):
        self.tmp.cleanup()

    def _src(self, name):
        return [s for s in AiderReader(self.home).sources() if s.rel.endswith(name)][0]

    def test_sources(self):
        rels = [s.rel for s in AiderReader(self.home).sources()]
        self.assertEqual(rels, [
            "a/.aider.chat.history.md",
            "code/proj/.aider.chat.history.md",
            "code/proj/.aider.input.history",
            "code/proj/.aider.llm.history",
        ])
        self.assertTrue(all(s.agent == "aider" for s in AiderReader(self.home).sources()))

    def test_records_chat(self):
        recs = list(AiderReader(self.home).records(self._src("proj/.aider.chat.history.md")))
        self.assertEqual(recs, [
            {"type": "session", "started": "2026-12-01 10:00:00"},
            {"type": "tool", "text": "Aider v0.86.1\nMain model: sonnet"},
            {"type": "user", "text": "ask Carol about the bug\nsecond line"},
            {"type": "assistant", "text": "Sure, here is the fix.\n\n```python\nprint(1)\n```"},
            {"type": "tool", "text": "Applied edit to a.py\nCommit abc123 fix"},
            {"type": "session", "started": "2026-12-02 09:00:00"},
            {"type": "user", "text": "<blank>"},
        ])

    def test_records_input(self):
        recs = list(AiderReader(self.home).records(self._src(".aider.input.history")))
        self.assertEqual(recs, [
            {"type": "input", "timestamp": "2026-12-01 10:00:01.123456", "text": "ask Carol about the bug\nsecond line"},
            {"type": "input", "timestamp": "2026-12-01 10:05:00.000001", "text": "/add a.py"},
        ])

    def test_records_llm(self):
        recs = list(AiderReader(self.home).records(self._src(".aider.llm.history")))
        self.assertEqual(recs, [
            {"type": "llm", "direction": "TO LLM", "timestamp": "2026-12-01T10:00:02", "messages": [
                {"role": "system", "text": "Act as an expert.\n"},
                {"role": "user", "text": "ask Carol about the bug\nsecond line"}]},
            {"type": "llm", "direction": "LLM RESPONSE", "timestamp": "2026-12-01T10:00:09", "messages": [
                {"role": "assistant", "text": "Sure, here is the fix."}]},
        ])

    def test_texts(self):
        r = AiderReader(self.home)
        out = []
        for name in (".aider.chat.history.md", ".aider.input.history", ".aider.llm.history"):
            for rec in r.records(self._src("proj/" + name)):
                got = list(r.texts(r.structural(rec)))
                strings = []
                def walk(v):
                    if isinstance(v, str):
                        strings.append(v)
                    elif isinstance(v, list):
                        for x in v:
                            walk(x)
                    elif isinstance(v, dict):
                        for k, x in v.items():
                            strings.append(k)
                            walk(x)
                walk(rec)
                self.assertEqual(sorted(s for _, s in got), sorted(strings))
                out.extend(got)
        d = {}
        for k, s in out:
            d.setdefault(k, set()).add(s)
        self.assertIn("ask Carol about the bug\nsecond line", d["human"])
        self.assertIn("Sure, here is the fix.", d["assistant"])
        self.assertIn("Applied edit to a.py\nCommit abc123 fix", d["tool_result"])
        self.assertIn("Act as an expert.\n", d["other"])
        self.assertIn("type", d["other"])
        self.assertNotIn("ask Carol about the bug\nsecond line", d["other"])
        self.assertTrue(set(d) <= {"human", "assistant", "thinking", "tool_input", "tool_result", "other"})

    def test_missing_install(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(list(AiderReader(empty).sources()), [])
            self.assertEqual(list(AiderReader(os.path.join(empty, "nope")).sources()), [])

    def test_registered(self):
        from mt.readers import aider, all_readers
        self.assertIs(aider.READER, AiderReader)
        self.assertIn("aider", [r.name for r in all_readers(self.home)])


if __name__ == "__main__":
    unittest.main()
