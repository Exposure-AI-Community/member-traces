import os
import shutil
import tempfile
import unittest
from collections import Counter
from unittest import mock

from mt.readers import windsurf
from mt.readers.base import leaves
from mt.readers.windsurf import WindsurfReader, gcm_decrypt, load_pb

# Made with Go's crypto/cipher: AES-256-GCM, key "safeCodeiumworldKeYsecretBalloon", nonce
# "0123456789ab", no additional data, plaintext 12 0a a2 01 07 12 05 "hello".
GO_VECTOR = "3031323334353637383961625740c82a1b4ba6ece40b98d7b5f1abbe07131ce8adc9e9c5337a4712"
NONCE = b"0123456789ab"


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


def seal(plain):
    """CTR is its own inverse: running the decryptor over the plaintext gives the ciphertext."""
    return NONCE + gcm_decrypt(NONCE + plain + bytes(16)) + bytes(16)


TRAJ = (
    ld(1, "traj-1") + ld(6, "cascade-1") + ld(10, "Login bug")
    + ld(7, ld(1, ld(1, "file:///home/alice/proj")))
    + ld(2, vi(1, 14) + ld(5, ld(1, vi(1, 1700000000)))
         + ld(19, ld(2, "ask Carol about the bug") + ld(3, ld(1, "see also")) + ld(3, ld(2, ld(1, "scope item") + vi(2, 3)))))
    + ld(2, vi(1, 15) + ld(20, ld(1, "Reading the file") + ld(3, "plan it") + ld(4, "SIGNATURE")
                         + ld(7, ld(1, "call-1") + ld(2, "view_file") + ld(3, '{"path": "/home/alice/a.py"}'))))
    + ld(2, vi(1, 8) + ld(28, ld(23, "ls -la") + ld(4, "total 0 alice")))
    + ld(2, vi(1, 9) + ld(6, ld(2, ld(20, ld(1, "sub answer") + ld(4, "SUBSIG")))))
)
MEMORY = ld(1, "mem-1") + ld(6, "Preferred style") + ld(5, ld(1, "Alice likes tabs"))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w") as fh:
        fh.write(data)


class CipherTest(unittest.TestCase):
    def test_go_vector(self):
        plain = gcm_decrypt(bytes.fromhex(GO_VECTOR))
        self.assertEqual(plain, bytes([0x12, 0x0A, 0xA2, 0x01, 0x07]) + b"\x12\x05hello")

    def test_openssl_matches_python(self):
        if not shutil.which("openssl"):
            self.skipTest("no openssl")
        blob = NONCE + os.urandom(70000) + bytes(16)
        fast = gcm_decrypt(blob)
        with mock.patch.object(windsurf.shutil, "which", return_value=None):
            slow = gcm_decrypt(blob)
        self.assertEqual(fast, slow)

    def test_load_pb(self):
        self.assertEqual(load_pb(seal(MEMORY))["5"], {"1": "Alice likes tabs"})
        self.assertEqual(load_pb(MEMORY)["6"], "Preferred style")      # an unencrypted build
        self.assertIsNone(load_pb(os.urandom(4000)))                   # wrong key / damaged
        self.assertIsNone(load_pb(b"short"))


class WindsurfReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        root = os.path.join(self.home, ".codeium", "windsurf")
        _write(os.path.join(root, "cascade", "cascade-1.pb"), seal(TRAJ))
        _write(os.path.join(root, "cascade", "broken.pb"), os.urandom(500))
        _write(os.path.join(root, "cascade", "notes.txt"), "x")
        _write(os.path.join(root, "implicit", "imp-1.pb"), seal(ld(1, TRAJ) + ld(5, ld(1, "scope"))))
        _write(os.path.join(root, "memories", "mem-1.pb"), seal(MEMORY))
        _write(os.path.join(root, "memories", "global_rules.md"), "Always greet Alice")
        _write(os.path.join(root, "mcp_config.json"), "{}")
        _write(os.path.join(self.home, ".codeium", "windsurf-next", "cascade", "n.pb"), seal(TRAJ))
        self.reader = WindsurfReader(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def _rec(self, rel):
        src = next(s for s in self.reader.sources() if s.rel == rel)
        return [self.reader.structural(r) for r in self.reader.records(src)]

    def test_sources(self):
        self.assertEqual(sorted(s.rel for s in self.reader.sources()), [
            "windsurf-next/cascade/n.pb",
            "windsurf/cascade/broken.pb",
            "windsurf/cascade/cascade-1.pb",
            "windsurf/implicit/imp-1.pb",
            "windsurf/memories/global_rules.md",
            "windsurf/memories/mem-1.pb",
        ])
        self.assertTrue(all(s.agent == "windsurf" and os.path.isfile(s.path) for s in self.reader.sources()))

    def test_unreadable_gives_nothing(self):
        self.assertEqual(self._rec("windsurf/cascade/broken.pb"), [])

    def test_cascade(self):
        (rec,) = self._rec("windsurf/cascade/cascade-1.pb")
        t = rec["cascade"]
        self.assertEqual(t["6"], "cascade-1")
        self.assertEqual(t["2"][1]["20"]["4"], "")                       # signature emptied
        self.assertEqual(t["2"][3]["6"]["2"]["20"]["4"], "")              # in subtrajectories too
        kinds = {}
        for k, s in self.reader.texts(rec):
            kinds.setdefault(s, set()).add(k)
        self.assertEqual(kinds["ask Carol about the bug"], {"human"})
        self.assertEqual(kinds["see also"], {"human"})
        self.assertEqual(kinds["scope item"], {"other"})
        self.assertEqual(kinds["Reading the file"], {"assistant"})
        self.assertEqual(kinds["sub answer"], {"assistant"})
        self.assertEqual(kinds["plan it"], {"thinking"})
        self.assertEqual(kinds["view_file"], {"tool_input"})
        self.assertEqual(kinds['{"path": "/home/alice/a.py"}'], {"tool_input"})
        self.assertEqual(kinds["ls -la"], {"tool_result"})
        self.assertEqual(kinds["total 0 alice"], {"tool_result"})
        self.assertEqual(kinds["Login bug"], {"other"})
        self.assertEqual(kinds["file:///home/alice/proj"], {"other"})
        self.assertNotIn("SIGNATURE", kinds)

    def test_texts_cover_every_string_once(self):
        for rel in ("windsurf/cascade/cascade-1.pb", "windsurf/implicit/imp-1.pb", "windsurf/memories/mem-1.pb",
                    "windsurf/memories/global_rules.md"):
            for rec in self._rec(rel):
                got = Counter(s for _, s in self.reader.texts(rec))
                self.assertEqual(got, Counter(leaves(rec)), rel)

    def test_implicit_and_memories(self):
        (imp,) = self._rec("windsurf/implicit/imp-1.pb")
        kinds = {s: k for k, s in self.reader.texts(imp)}
        self.assertEqual(kinds["ask Carol about the bug"], "human")
        self.assertEqual(kinds["scope"], "other")
        self.assertEqual(imp["implicit"]["1"]["2"][1]["20"]["4"], "")
        (mem,) = self._rec("windsurf/memories/mem-1.pb")
        self.assertEqual(mem["memories"]["5"], {"1": "Alice likes tabs"})
        self.assertEqual({k for k, _ in self.reader.texts(mem)}, {"other"})
        (md,) = self._rec("windsurf/memories/global_rules.md")
        self.assertEqual(md, {"text": "Always greet Alice"})


if __name__ == "__main__":
    unittest.main()
