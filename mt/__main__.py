"""python3 -m mt <login|scan|judge|apply|verify|status|report|next QUEUE [N]|submit|upload [--url URL] [--label NAME]>"""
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
            if not yes and input("Upload it? [y/N] ").strip().lower() != "y":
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
