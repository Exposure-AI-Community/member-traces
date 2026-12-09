"""End to end on a made-up home: planted secret, email, phone and a name must be gone from the copy."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "sk-ant-api03-" + "Qz7Lm2Xv9Rk4Tn8Wp3Yc6Hb1Jd5Fg0Sa" * 2 + "-AAAA"
PW = "hunter2-Zebra-9917-xk"


def run(home, *args, stdin=None):
    env = dict(os.environ, HOME=home, MT_HOME=os.path.join(home, "mt"), PYTHONPATH=ROOT)
    env.pop("CLAUDE_CONFIG_DIR", None)
    p = subprocess.run([sys.executable, "-m", "mt", *args], env=env, input=stdin, capture_output=True, text=True, cwd=home)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout[p.stdout.index("\n{") if p.stdout.lstrip().startswith("progress") else 0:])


class EndToEnd(unittest.TestCase):
    def test_flow(self):
        home = tempfile.mkdtemp()
        proj = os.path.join(home, ".claude", "projects", "-home-x-app")
        os.makedirs(proj)
        with open(os.path.join(home, ".env"), "w") as fh:
            fh.write("DB_PASSWORD=%s\n" % PW)
        rows = [
            {"type": "user", "uuid": "u1", "cwd": home, "message": {"role": "user", "content": "Sezgin Yılmaz'a sor, anahtar %s ve mail sezgin.yilmaz@gmail.com tel 0532 123 45 67" % KEY}},
            {"type": "assistant", "uuid": "a1", "message": {"id": "m1", "role": "assistant", "content": [
                {"type": "text", "text": "Tamam, Sezgin'e yazdım."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "psql postgres://app:%s@db/x # key tail %s" % (PW, KEY[20:60])}}]}},
        ]
        with open(os.path.join(proj, "s1.jsonl"), "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        rows.insert(0, {"type": "queue-operation", "operation": "enqueue", "content": rows[0]["message"]["content"]})
        rows[1]["promptSource"] = "typed"
        with open(os.path.join(proj, "s1.jsonl"), "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        c = run(home, "scan")
        self.assertEqual(c["sessions"], 1)
        self.assertGreater(c["queues"]["read"], 0)      # the typed prompt reaches the read queue though it was seen before
        # judge: answer every candidate; names are people, the rest is not sensitive
        while True:
            b = run(home, "next", "candidates", "50")
            if not b["items"]:
                break
            v = [{"id": i["id"], "type": "person" if i["hint"] == "name" and "Sezgin" in i["value"] or "Yılmaz" in i["value"] else "not_sensitive"} for i in b["items"]]
            run(home, "submit", stdin=json.dumps({"batch_id": b["batch_id"], "verdicts": v}))
        run(home, "apply")
        res = run(home, "verify")
        self.assertTrue(res["ok"], res)
        out = ""
        for d, _, fs in os.walk(os.path.join(home, "mt", "out")):
            for f in fs:
                out += open(os.path.join(d, f), encoding="utf-8").read()
        self.assertTrue(out)
        for bad in (KEY, KEY[20:60], PW, "sezgin.yilmaz", "Sezgin", "Yılmaz", "123 45 67"):
            self.assertNotIn(bad, out)
        self.assertIn("Tamam", out)
        self.assertTrue(run(home, "report")["rotate"])
        # an audit judge that reports a stand-in must not start a chain of replacements
        import re
        fake = re.search(r"Tamam, ([^']+)'", out).group(1)
        b = run(home, "next", "audit", "5")
        r = run(home, "submit", stdin=json.dumps({"batch_id": b["batch_id"], "found": [{"value": fake, "type": "person"}]}))
        self.assertFalse(run(home, "status")["needs_apply"], r)


if __name__ == "__main__":
    unittest.main()
