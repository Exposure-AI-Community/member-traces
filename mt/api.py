"""What the MCP server and the command line call. Plain dicts in and out."""
import os
import subprocess
import sys

from . import engine


def status():
    st = engine.get_status()
    try:
        L = engine.ledger()
        st["queues"] = L.remaining()
        st["counts"] = L.meta("scan_counts") or {}
        st["needs_apply"] = engine.needs_apply(L)
        from . import jev
        st["token"] = jev.available()
        st["login"] = "python3 %s login" % os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cli.py")
        L.close()
    except Exception as e:
        st.setdefault("queues", {"candidates": 0, "read": 0, "audit": 0})
        st.setdefault("counts", {})
        st["error"] = st.get("error") or str(e)
    pid = st.get("pid")
    if st.get("phase") in ("scanning", "applying", "verifying") and pid:
        try:
            os.kill(pid, 0)
        except OSError:
            st["phase"], st["error"] = "failed", "the %s job stopped unexpectedly; see %s" % (st.get("job"), engine._state("job.log"))
    return st


def start(job):
    if job not in ("scan", "apply", "verify", "judge"):
        return {"started": False, "reason": "unknown job"}
    st = status()
    if st.get("phase") in ("scanning", "applying", "verifying"):
        return {"started": False, "reason": "a %s job is already running" % st.get("job")}
    log = open(engine._state("job.log"), "w")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, MT_HOME=engine.MT_HOME)
    p = subprocess.Popen([sys.executable, "-m", "mt", job], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, cwd=root, start_new_session=True)   # cwd=root: -m finds this mt, not the project's
    engine.set_status(phase={"scan": "scanning", "apply": "applying", "verify": "verifying"}[job], job=job, pid=p.pid, error=None)
    return {"started": True, "reason": "running in the background; poll status"}


next_batch = engine.next_batch
submit = engine.submit
report = engine.report
upload = engine.upload
