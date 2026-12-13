"""python3 -m mt <donate [--yes]|login|scan|judge|apply|verify|status|report|next QUEUE [N]|submit|upload [--url URL] [--label NAME]>"""
import json
import sys

from . import api, engine


def main(argv):
    cmd = argv[0] if argv else "status"
    try:
        if cmd in ("scan", "apply", "verify", "judge"):
            out = getattr(engine, cmd)()
        elif cmd == "login":                     # typed in a terminal, never pasted into a chat
            import getpass
            import os
            tok = getpass.getpass("Exposure API token (exp_live_...): ").strip()
            if not tok.startswith("exp_live_"):
                print("That is not an Exposure token. Make one on exposureai.org: Members, Dashboard, API tokens.")
                return 1
            path = engine._state("token")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.write(fd, tok.encode())
            os.close(fd)
            out = {"saved": path}
        elif cmd == "donate":                    # the whole thing in one go, no chat needed
            from . import jev
            if not jev.available():
                print("Sign in first:  python3 %s login" % sys.argv[0])
                return 1
            wizard = "--wizard" in argv         # the wizard draws the screen: it gets progress lines and one result line
            c = engine.scan()
            a = engine.apply()
            v = engine.verify()
            rep = api.report()
            found = c.get("entities") or {}
            j = c.get("judge") or {}
            people = (j.get("verdicts") or {}).get("person", 0)
            if wizard:
                print("result " + json.dumps({"ok": v["ok"], "leftovers": v["leftovers"], "chats": a.get("files", 0), "secrets": found.get("secret", 0), "emails": found.get("email", 0),
                                              "phones": found.get("phone", 0), "names": people, "out": rep["out_dir"], "report": rep["html"], "rotate": [r["name"] for r in rep["rotate"][:12]]}), flush=True)
                if not v["ok"]:
                    return 1
                up = api.upload(None, None)
                print("uploaded " + json.dumps(up), flush=True)
                return 0 if up.get("uploaded") else 1
            print("\n  Found and replaced with [redacted]:")
            print("    %s secrets, %s emails, %s phone numbers, %s names" % tuple("{:,}".format(n) for n in (found.get("secret", 0), found.get("email", 0), found.get("phone", 0), people)))
            print("  Anonymized copy   %s  (%s chats)" % (rep["out_dir"], "{:,}".format(a.get("files", 0))))
            print("  Report            %s" % rep["html"])
            if not v["ok"]:
                print("\n  Verification did not pass (%s). Nothing is uploaded." % v["leftovers"])
                return 1
            if rep["rotate"]:
                print("  Rotate these keys, they appeared in your chats: " + ", ".join(r["name"] for r in rep["rotate"][:12]))
            if "--yes" not in argv and input("\n  Verification passed. Upload the anonymized copy to Exposure? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                print("  Nothing was sent.")
                return 0
            up = api.upload(None, None)
            print("  \033[32m✓\033[0m Uploaded %s. Thank you." % ("%.1f MB" % (up["bytes"] / 1e6)) if up.get("uploaded") else "  Upload failed: %s" % up.get("reason"))
            return 0 if up.get("uploaded") else 1
        elif cmd == "status":
            out = api.status()
        elif cmd == "report":
            out = api.report()
        elif cmd == "next":
            out = api.next_batch(argv[1] if len(argv) > 1 else "candidates", int(argv[2]) if len(argv) > 2 else 40)
        elif cmd == "submit":
            d = json.load(sys.stdin)
            out = api.submit(d["batch_id"], d.get("verdicts") or [], d.get("found") or [])
        elif cmd == "upload":
            yes = "--yes" in argv
            rest = [x for x in argv[1:] if x != "--yes"]
            opt = dict(zip(rest[0::2], rest[1::2]))
            rep = api.report()
            print("Anonymized copy: %s\nReport: %s\nTo: %s" % (rep["out_dir"], rep["html"], (opt.get("--url") or "the address in MT_UPLOAD_URL").split("?")[0]))
            if not yes and input("Upload it? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                print("Nothing was sent.")
                return 0
            out = api.upload(opt.get("--url"), opt.get("--label"))
        else:
            print(__doc__)
            return 2
    except Exception as e:
        if cmd in ("scan", "apply", "verify"):
            engine.set_status(phase="failed", error="%s: %s" % (type(e).__name__, e), progress=None)
        raise
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
