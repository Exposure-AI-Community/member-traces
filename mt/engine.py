"""The engine: scan -> judge -> apply -> verify. Deterministic; the only model in the loop is the judge,
and it only answers "what is this string?" through next_batch/submit."""
import hashlib
import json
import os
import random
import re
import secrets as _rand
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
import multiprocessing
from multiprocessing import Pool

from . import pii, secrets
from .ledger import Ledger
from .match import WORDY, Literals, variants
from .readers import all_readers
from .readers.base import leaves

try:
    from . import names as N
except ImportError:          # names.py is optional at import time; without it names are replaced as plain literals
    N = None

HOME = os.path.expanduser("~")
MT_HOME = os.environ.get("MT_HOME") or os.path.join(HOME, ".local", "share", "member-traces")
OUT = os.path.join(MT_HOME, "out")
GENERIC_USERS = {"root", "ubuntu", "user", "admin", "ec2-user", "runner", "home", "dev", "pi", "debian", "vagrant", "codespace", "node"}
# made-up places built from ordinary words, never from first names (a stand-in must not look like a judged person)
ADDRESSES = ["Örnek Mah. Deneme Sok. No:12 D:3, Merkez/Örnekil", "Numune Mah. 1453. Sok. No:7, Merkez/Örnekil", "12 Example Street, Flat 4, Sampletown EX1 9ZZ",
             "Örnek Cad. No:48 K:2, Merkez/Örnekil", "100 Sample Avenue, Suite 210, Exampleville, EX 62701", "Deneme Bulvarı No:101 D:9, Merkez/Örnekil"]


def _state(name):
    os.makedirs(MT_HOME, mode=0o700, exist_ok=True)
    return os.path.join(MT_HOME, name)


def ledger():
    return Ledger(_state("ledger.db"))


def set_status(**kw):
    p = _state("status.json")
    cur = get_status()
    cur.update(kw, at=time.time())
    with open(p + ".tmp", "w") as fh:
        json.dump(cur, fh)
    os.replace(p + ".tmp", p)


def get_status():
    try:
        return json.load(open(_state("status.json")))
    except (OSError, ValueError):
        return {"phase": "new", "progress": None, "error": None}


_LABEL = {"scan": "Reading your chats", "judge": "Judging names", "apply": "Redacting", "verify": "Checking the copy", "upload": "Uploading"}


def _progress(step, done, total):
    """One line that updates in place on a terminal; plain `progress step n/total` lines in a log."""
    if sys.stdout.isatty():
        end = done >= total
        sys.stdout.write("\r  %s %-20s %s%s" % ("\033[32m✓\033[0m" if end else "\033[2m◌\033[0m", _LABEL[step], ("{:,}".format(total) if end else "{:,} / {:,}".format(done, total)), "\033[K\n" if end else "\033[K"))
        sys.stdout.flush()
    else:
        print("progress %s %d/%d" % (step, done, total), flush=True)


def _workers():
    """Worker processes. The whole tool is meant to stay under about 1 GB: the shared matcher plus
    roughly 100 MB of private memory a worker, so at most 6, fewer when memory is short. (A run with
    12 workers that each built their own matcher got a 15 GB laptop's browser killed.)"""
    n = max(1, min(6, (os.cpu_count() or 2) - 2))
    try:
        with open("/proc/meminfo") as fh:
            free_gb = next(int(line.split()[1]) for line in fh if line.startswith("MemAvailable")) / 1e6
        n = max(1, min(n, int(free_gb / 0.5)))
    except (OSError, StopIteration, ValueError):
        pass
    return n


def _shared_pool(init, snap):
    """A pool whose workers share the matcher instead of each building its own (750 MB apiece on a
    big ledger). Where the system can fork, the parent builds it once and the workers inherit the
    pages; elsewhere each worker builds it, so there are fewer of them."""
    if "fork" in multiprocessing.get_all_start_methods():
        init(snap)
        return multiprocessing.get_context("fork").Pool(_workers(), initializer=_polite)
    return Pool(min(2, _workers()), initializer=init, initargs=(snap,))


def _polite():
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass


def mask(v: str) -> str:
    return v[:4] + "…(%d chars)" % len(v)


# ---------------------------------------------------------------- scan

_READERS = None
_SEEN = set()


def _readers():
    global _READERS
    if _READERS is None:
        _READERS = {r.name: r for r in all_readers(HOME)}
    return _READERS


def _ctx(text, a, b, pad=70):
    return text[max(0, a - pad):b + pad].replace("\n", " ")


_CAPWORD = re.compile(r"(?<=[a-zçğıöşü,;] )([A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,})\b")


def _common():
    return N._wordsets()[0] | N._wordsets()[1] if N is not None else frozenset()


def _scan_source(arg):
    rname, rel, path = arg
    from .readers.base import Source
    r = _readers()[rname]
    src = Source(rname, rel, path)
    sure, cand, human, cwds = {}, {}, [], set()
    if getattr(r, "skip", None) and r.skip(src):
        return {"skipped": 1}

    def note(hint, value, ctx, is_human):
        c = cand.get(value)
        if c is None:
            c = cand[value] = [hint, 0, 0, []]
        c[1] += 1
        c[2] |= is_human
        if len(c[3]) < 2 and ctx:
            c[3].append(ctx)

    n = 0
    try:
        for rec in r.records(src):
            n += 1
            if isinstance(rec.get("cwd"), str):
                cwds.add(rec["cwd"])
            rec = r.structural(rec)
            for kind, text in r.texts(rec):
                if len(text) < 6:
                    continue
                is_h = int(kind == "human")
                if is_h:                         # before the dedup: the same prompt often appears earlier as a queue record
                    human.append(text)
                if len(text) >= 64:
                    h = hash(text)
                    if h in _SEEN:
                        continue
                    _SEEN.add(h)
                for v, rule, ok in secrets.find_in_text(text):
                    if ok:
                        s = sure.setdefault(("secret", v), [0, rule])
                        s[0] += 1
                    else:
                        i = text.find(v)
                        note("secret", v, _ctx(text, i, i + len(v)), is_h)
                for v, a, b in secrets.unknown_tokens(text):
                    note("secret", v, _ctx(text, a, b, 50), is_h)
                for k, v, ok in pii.find(text):
                    if ok:
                        s = sure.setdefault((k, v), [0, k])
                        s[0] += 1
                    else:
                        i = text.find(v)
                        note("id", v, _ctx(text, i, i + len(v)), is_h)
                if N is not None:
                    for v, a, b in N.name_candidates(text):
                        note("name", v, _ctx(text, a, b), is_h)
                    if is_h:                     # what the person typed: any capitalised word mid-sentence that is no dictionary word
                        for m in _CAPWORD.finditer(text):
                            if m.group(1).lower() not in _common():
                                note("name", m.group(1), _ctx(text, m.start(1), m.end(1)), 1)
    except Exception as e:                       # one unreadable file must not stop the run
        return {"error": "%s: %s" % (rel, e), "records": n}
    return {"records": n, "sure": sure, "cand": cand, "human": human, "cwds": cwds}


def _sources():
    out = []
    for r in _readers().values():
        try:
            for s in r.sources():
                out.append((r.name, s.rel, s.path))
        except Exception as e:
            print("reader %s failed to list sources: %s" % (r.name, e), file=sys.stderr)
    return out


def _handle_fake():
    return "dev" + "".join(_rand.choice("abcdefghijkmnpqrstuvwxyz") for _ in range(5))


def add_sure(L, kind, value, source, name=None, hits=0, cache=None):
    """Put a sure finding in the ledger with a stand-in of the same shape."""
    if L.entity(kind, value):
        if hits:
            L.add_entity(kind, value, None, source, hits=hits)
        return
    cache = cache if cache is not None else {}
    if kind == "secret":
        fake = secrets.fake_like(value)
    elif kind == "email":
        key = ("email", value.lower())
        fake = pii.fake("email", value, len([k for k in cache if k[0] == "email"]) + 1 + (L.meta("email_n") or 0), cache.get(key))
        cache.setdefault(key, fake)
    elif kind == "phone":
        key = ("phone", "".join(c for c in value if c.isdigit())[-10:])
        fake = pii.fake("phone", value, 0, cache.get(key))
        cache.setdefault(key, fake)
    elif kind == "handle":
        fake = _handle_fake()
    elif kind == "address":
        fake = _address_fake(value)
    else:
        fake = pii.fake(kind, value, 0) if kind in ("tckn", "iban") else secrets.fake_like(value)
    L.add_entity(kind, value, fake, source, name=name, hits=hits)


def scan():
    set_status(phase="scanning", progress={"done": 0, "total": 0, "note": "listing sessions"}, error=None)
    srcs = _sources()
    sure, cand, human, cwds, stats = {}, {}, {}, set(), Counter()
    errors = []
    with Pool(_workers(), initializer=_polite) as pool:
        for i, res in enumerate(pool.imap_unordered(_scan_source, srcs, chunksize=2), 1):
            stats["skipped"] += res.get("skipped", 0)
            stats["records"] += res.get("records", 0)
            if res.get("error"):
                errors.append(res["error"])
            for k, (c, name) in res.get("sure", {}).items():
                s = sure.setdefault(k, [0, name])
                s[0] += c
            for v, (hint, c, h, ctxs) in res.get("cand", {}).items():
                e = cand.get(v)
                if e is None:
                    cand[v] = [hint, c, h, ctxs]
                else:
                    e[1] += c
                    e[2] |= h
                    if len(e[3]) < 2:
                        e[3].extend(ctxs[:2 - len(e[3])])
            for t in res.get("human", []):
                human.setdefault(hashlib.sha1(t.encode("utf-8", "replace")).hexdigest(), t)
            cwds |= res.get("cwds", set())
            if i % 20 == 0 or i == len(srcs):
                set_status(progress={"done": i, "total": len(srcs), "note": "reading sessions"})
                _progress("scan", i, len(srcs))
    set_status(progress={"done": len(srcs), "total": len(srcs), "note": "writing ledger"})
    L = ledger()
    cache = {}
    L.db.execute("DELETE FROM entity WHERE source='trace'")     # rule findings are rebuilt by every scan; judged ones stay
    for name, value, src in secrets.harvest_disk(HOME, cwds):
        add_sure(L, "secret", value, "disk", name=name)
    for (kind, value), (c, name) in sure.items():
        add_sure(L, kind, value, "trace", name=name, hits=c, cache=cache)
        if kind == "email":                      # the name before the @ is usually their login everywhere else too
            local = value.split("@")[0]
            if len(local) >= 6 and local.lower() not in pii.ROLE and local.lower() not in _common() and re.search(r"[A-Za-z]", local):
                add_sure(L, "handle", local, "trace", name="email name")
    user = os.path.basename(HOME.rstrip("/"))
    if len(user) >= 4 and user.lower() not in GENERIC_USERS:
        add_sure(L, "handle", user, "identity", name="os username")
    try:
        gname = subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True, timeout=5).stdout.strip()
        if gname:
            cand.setdefault(gname, ["name", 1, 1, ["git config user.name = " + gname]])
    except (OSError, subprocess.SubprocessError):
        pass
    known = {r["value"] for r in L.entities()}
    n_c = 0
    listed = N._forms() if N is not None else {}
    for v, (hint, c, h, ctxs) in cand.items():
        # a capitalised run with no word from the name lists is a title or product 49 times in 50 (measured):
        # judged in bulk without context instead of one by one
        if hint == "name" and " " in v and not h and not any(w in listed for w in v.split()):
            hint, ctxs = "phrase", []
        if v not in known:
            L.add_candidate(hint, v, c, h, ctxs)
            n_c += 1
    done_read = set(L.meta("read_hashes") or [])
    buf, size = [], 0
    for hsh, t in human.items():
        if hsh in done_read:
            continue
        done_read.add(hsh)
        for i in range(0, len(t), 6000):
            piece = t[i:i + 6000]
            if size + len(piece) > 6000 and buf:
                L.add_chunk("read", "\n\n-----\n\n".join(buf))
                buf, size = [], 0
            buf.append(piece)
            size += len(piece)
    if buf:
        L.add_chunk("read", "\n\n-----\n\n".join(buf))
    L.meta("read_hashes", sorted(done_read))
    counts = dict(sessions=len(srcs), records=stats["records"], skipped_own=stats["skipped"], errors=len(errors),
                  entities=dict(Counter(r["kind"] for r in L.entities())), candidates=n_c, queues=L.remaining())
    L.meta("scan_counts", counts)
    L.meta("scan_errors", errors[:50])
    L.close()
    set_status(phase="scanned", progress=None, counts=counts)
    from . import jev
    if jev.available() and os.environ.get("MT_JUDGE") != "chat":
        counts["judge"] = judge()
        counts["queues"] = counts["judge"]["queues"]
    return counts


# ---------------------------------------------------------------- apply

_LIT = None
_NAMES = None
_MARK = re.compile("\ue000(\\d+)\ue001")
_MEMO = {}


REDACTED = "[redacted]"
STANDINS = os.environ.get("MT_STYLE") == "standin"      # default: sensitive words become [redacted]; "standin" writes made-up look-alikes


def _snapshot(L):
    ents = L.entities()
    lit = []
    for e in ents:
        if e["kind"] == "person" and N is not None:
            continue
        d = {"value": e["value"], "surrogate": e["surrogate"], "kind": e["kind"]}
        if e["kind"] == "secret" and e["source"] == "jev":
            d["kind"] = "token"                  # replaced as a precaution, not a known credential: the string itself is enough
        if not STANDINS:
            if d["kind"] == "secret":
                d["shown"] = REDACTED            # the whole secret reads [redacted]; encoded copies and fragments still get same-length noise
            else:
                d["surrogate"] = REDACTED
        lit.append(d)
        if e["kind"] == "handle":
            for f in (str.lower, str.upper, str.capitalize):
                if f(e["value"]) != e["value"]:
                    lit.append({"value": f(e["value"]), "surrogate": f(e["surrogate"]) if STANDINS else REDACTED, "kind": "handle"})
    people = [{"value": e["value"], "surrogate": e["surrogate"] if STANDINS else REDACTED, "match": e["match"] or "anywhere"} for e in ents if e["kind"] == "person"]
    return {"literals": lit, "people": people if N is not None else []}


def _init(snap_path):
    global _LIT, _NAMES
    _polite()
    snap = json.load(open(snap_path))
    _LIT = Literals(snap["literals"])
    _NAMES = N.compile_names(snap["people"]) if (N is not None and snap["people"]) else None
    _MEMO.clear()


def _fix(s):
    if len(s) < 4:
        return s
    if 48 <= len(s) <= 4096:
        got = _MEMO.get(s)
        if got is not None:
            return got
    if _NAMES is None:
        out, _ = _LIT.sub(s)
    else:                                        # one pass in effect: the name pass never sees a stand-in the literal pass wrote
        hold = []
        out, n = _LIT.sub(s, hold)
        for _ in range(3):                       # a match can hide its neighbour ("ali-veli": one regex pass takes one)
            out, k = _NAMES.sub(out)
            if not k:
                break
        if n:
            out = _MARK.sub(lambda m: hold[int(m.group(1))], out)
    if 48 <= len(s) <= 4096 and len(_MEMO) < 50_000:      # bounded: at most about 400 MB of remembered strings per worker
        _MEMO[s] = out
    return out


def _scrub(v):
    if isinstance(v, str):
        return _fix(v)
    if isinstance(v, list):
        return [_scrub(x) for x in v]
    if isinstance(v, dict):
        return {_fix(k): _scrub(x) for k, x in v.items()}
    return v


def _apply_source(arg):
    rname, rel, path = arg
    from .readers.base import Source
    r = _readers()[rname]
    src = Source(rname, rel, path)
    if getattr(r, "skip", None) and r.skip(src):
        return {"skipped": 1}
    dest = os.path.join(OUT, rname, _fix(rel))
    if not dest.endswith(".jsonl"):
        dest += ".jsonl"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        with open(dest + ".part", "w", encoding="utf-8") as out:
            st = r.transform(src, _scrub, out)
        os.replace(dest + ".part", dest)
    except Exception as e:
        return {"error": "%s: %s" % (rel, e)}
    samples = []
    try:                                        # a few random pieces of the output, for the audit judge
        size = os.path.getsize(dest)
        with open(dest, encoding="utf-8", errors="replace") as fh:
            for _ in range(2):
                fh.seek(random.randrange(max(1, size)))
                fh.readline()
                line = fh.readline()
                if not line:
                    continue
                try:
                    big = [s for s in leaves(json.loads(line)) if len(s) >= 300 and not s.startswith("[removed:")]
                except ValueError:
                    continue
                if big:
                    s = random.choice(big)
                    o = random.randrange(max(1, len(s) - 3000))
                    samples.append(s[o:o + 3000])
    except OSError:
        pass
    st = dict(st)
    st.update(files=1, bytes=os.path.getsize(dest), samples=samples)
    return st


def apply():
    set_status(phase="applying", progress={"done": 0, "total": 0, "note": "building matcher"}, error=None)
    L = ledger()
    if STANDINS:
        repair_names(L)
    fd, snap = tempfile.mkstemp(dir=MT_HOME, suffix=".snap")
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(_snapshot(L), fh)
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT, mode=0o700)
    srcs = _sources()
    tot, samples, errors = Counter(), [], []
    try:
        with _shared_pool(_init, snap) as pool:
            for i, res in enumerate(pool.imap_unordered(_apply_source, srcs, chunksize=2), 1):
                if res.get("error"):
                    errors.append(res["error"])
                samples.extend(res.pop("samples", []))
                for k, v in res.items():
                    if isinstance(v, int):
                        tot[k] += v
                if i % 20 == 0 or i == len(srcs):
                    set_status(progress={"done": i, "total": len(srcs), "note": "writing anonymized copy"})
                    _progress("apply", i, len(srcs))
    finally:
        os.unlink(snap)
    L.db.execute("DELETE FROM chunk WHERE queue='audit'")
    rounds = L.meta("audit_rounds") or 0
    if rounds < 2:                               # ponytail: two sampled audit rounds, raise if judges keep finding things in the second
        random.shuffle(samples)
        for s in samples[:300]:
            L.add_chunk("audit", s)
        L.meta("audit_rounds", rounds + 1)
    L.meta("entities_at_apply", len(L.entities()))
    counts = dict(tot, errors=len(errors))
    L.meta("apply_counts", counts)
    L.meta("apply_errors", errors[:50])
    L.close()
    set_status(phase="applied", progress=None, apply=counts)
    return counts


# ---------------------------------------------------------------- verify

_SURR = None
_CLEARED, _ORIG = set(), set()   # judged not sensitive / every value the scan saw in the originals


def _init_verify(snap_path):
    global _SURR, _NAMES
    _polite()
    snap = json.load(open(snap_path))
    _SURR = set(snap["surrogates"])
    global _CLEARED, _ORIG
    _CLEARED, _ORIG = set(snap["cleared"]), set(snap["orig"])
    _NAMES = N.compile_names(snap["people"]) if (N is not None and snap["people"]) else None
    _SEEN.clear()


def _is_surrogate(v):
    return v in _SURR or any(v in s for s in _SURR if len(s) >= len(v) and len(v) >= 12)


def _verify_file(path):
    left = Counter()
    examples = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                for s in leaves(rec):
                    if len(s) < 6:
                        continue
                    if len(s) >= 64:
                        h = hash(s)
                        if h in _SEEN:
                            continue
                        _SEEN.add(h)
                    for v, rule, ok in secrets.find_in_text(s):
                        if ok and v not in _SURR and not _is_surrogate(v) and v not in _CLEARED:
                            k = "secret pattern: " + rule.split(":")[0] if v in _ORIG else "byproduct"
                            left[k] += 1
                            examples.setdefault(k, mask(v))
                    for k, v, ok in pii.find(s):
                        if ok and v not in _SURR and not any(v in x for x in _SURR) and v not in _CLEARED:
                            k = k if v in _ORIG else "byproduct"
                            left[k] += 1
                            examples.setdefault(k, mask(v))
                    if _NAMES is not None:
                        for a, b, val in _NAMES.find(s):
                            left["name"] += 1
                            examples.setdefault("name", mask(val))
    except OSError as e:
        left["unreadable file"] += 1
        examples["unreadable file"] = str(e)
    return dict(left), examples


def verify():
    """Independent check of the written copy. Passes only when nothing known is left."""
    set_status(phase="verifying", progress={"done": 0, "total": 0, "note": "searching the copy for every known value"}, error=None)
    L = ledger()
    ents = L.entities()
    surr = {e["surrogate"] for e in ents} | {REDACTED}
    needles, wordy = {}, set()
    for e in ents:
        if e["kind"] == "person":
            continue
        forms = [e["value"]]
        if e["kind"] == "secret":
            forms += [lit for lit, _ in variants(e["value"], e["surrogate"])]
        for f in forms:
            j = json.dumps(f, ensure_ascii=False)[1:-1]
            for x in {f, j}:
                if len(x) >= 6 and x not in surr:
                    needles[x] = e["id"]
                    if e["kind"] in WORDY:
                        wordy.add(x)
    left, examples = Counter(), {}
    # 1) plain fixed-string search with grep: a different code path from the replacer
    fd, nf = tempfile.mkstemp(dir=MT_HOME, suffix=".needles")
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(n for n in needles if "\n" not in n) + "\n")
    try:
        if needles and shutil.which("grep"):
            p = subprocess.run(["grep", "-rFoh", "-f", nf, OUT], capture_output=True)
            hits = Counter(p.stdout.decode("utf-8", "replace").split("\n"))
            hits.pop("", None)
            if hits:
                # grep sees the raw file: "\n01J..." there is a line break then an ID, and 307 inside 0.01507307 is
                # not the ID 307. Count the hits again as whole values: no escape before, no digit run around.
                def whole(n):
                    letter = "[A-Za-z]|[^\\x00-\\x7f]"       # any non-ASCII character counts as a letter
                    w = n in wordy               # the replacer takes a handle or place as a whole word only, so do we
                    left = "(?<![0-9])" if n[0].isdigit() else "(?<!%s)" % letter if w and n[0].isalpha() else "(?<!\\\\)" if n[0] in "ntrbfu" else ""
                    right = "(?![0-9])" if n[-1].isdigit() else "(?!%s)" % letter if w and n[-1].isalpha() else ""
                    return left + re.escape(n) + right
                p = subprocess.run(["grep", "-rhoP", "|".join(whole(n) for n in hits), OUT], capture_output=True)
                if p.returncode < 2:
                    hits = Counter(p.stdout.decode("utf-8", "replace").split("\n"))
                    hits.pop("", None)
            for n, c in hits.items():
                if any(n in s for s in surr):   # a piece of one of our own stand-ins (tested here, on the few hits: for every needle it is quadratic)
                    continue
                e = next((x for x in ents if x["id"] == needles.get(n)), None)
                key = "known %s still present" % (e["kind"] if e else "value")
                left[key] += c
                examples.setdefault(key, mask(n) + (" [%s]" % e["name"] if e and e["name"] else ""))
            grep_used = True
        else:
            grep_used = False
    finally:
        os.unlink(nf)
    # 2) re-run every detector on the copy: anything it finds that is not one of our stand-ins is a leftover
    files = [os.path.join(d, f) for d, _, fs in os.walk(OUT) for f in fs if f.endswith(".jsonl")]
    fd, snap = tempfile.mkstemp(dir=MT_HOME, suffix=".snap")
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as fh:
        cands = L.db.execute("SELECT value, verdict FROM candidate").fetchall()
        json.dump({"surrogates": sorted(surr), "people": _snapshot(L)["people"],
                   "cleared": [c[0] for c in cands if c[1] == "not_sensitive"],
                   "orig": [c[0] for c in cands] + [e["value"] for e in ents]}, fh)
    try:
        with _shared_pool(_init_verify, snap) as pool:
            for i, (l, ex) in enumerate(pool.imap_unordered(_verify_file, files, chunksize=4), 1):
                left.update(l)
                for k, v in ex.items():
                    examples.setdefault(k, v)
                if i % 40 == 0 or i == len(files):
                    set_status(progress={"done": i, "total": len(files), "note": "re-running detectors on the copy"})
                    _progress("verify", i, len(files))
    finally:
        os.unlink(snap)
    # a pattern hit that the scan never saw in the originals was made by a replacement (half of it is stand-in):
    # counted, not blocking
    byp = left.pop("byproduct", 0)
    res = {"ok": not left, "leftovers": dict(left), "byproducts": byp, "examples": examples, "files": len(files), "needles": len(needles), "grep": grep_used}
    L.meta("verify", res)
    L.close()
    set_status(phase="verified" if res["ok"] else "applied", progress=None, verify=res)
    return res


# ---------------------------------------------------------------- judge

def _k(s):
    """Comparison key for name parts: the matcher ignores case and Turkish diacritics, so must we."""
    return N.fold(s) if N is not None else s.casefold()


_CONS, _VOW = "bcdghklmnrstvyz", "aeıioöuü"


def _synth_name(part, banned, rng):
    """A made-up name with the same suffix class as `part`: the list of real stand-ins is a few
    hundred long and a big corpus has thousands of people."""
    cls = N.name_class(part) if N is not None else None
    for _ in range(4000):
        w = rng.choice(_CONS) + rng.choice(_VOW) + rng.choice(_CONS) + rng.choice(_VOW) + rng.choice(["", "", "n", "r", "l", "m", "k", "t", "s", "z"])
        if rng.random() < 0.4:
            w = w[:2] + rng.choice("lnrs") + w[2:]
        fake = w.capitalize()
        if _k(fake) not in banned and (N is None or (N.name_class(fake) == cls and not _real_prefix(_k(fake), banned))):
            return fake
    return "Kişi%d" % len(banned)


def _real_prefix(fake, banned):
    return any(fake[:k] in banned for k in range(5, len(fake)))


def _name_seed(L):
    seed = L.meta("seed")
    if not seed:
        seed = _rand.token_hex(16)
        L.meta("seed", seed)
    return seed


def _part_surrogate(L, p, taken, seed):
    """Stand-in for one name part; unique, and never a real name part of this ledger."""
    key = p.casefold()
    fk = _k(p)
    row = L.db.execute("SELECT surrogate FROM namepart WHERE part=?", (key,)).fetchone()
    if row:
        return row[0]
    fake = N.pick_surrogate(p, taken | {fk}, bytes.fromhex(seed)) if N is not None else None
    if not fake or _k(fake) in taken or _k(fake) == fk or _real_prefix(_k(fake), taken):
        fake = _synth_name(p, taken | {fk}, random.Random(seed + key))
    L.db.execute("INSERT INTO namepart VALUES(?,?)", (key, fake))
    taken.add(_k(fake))
    return fake


def _taken(L):
    return {_k(r["part"]) for r in L.db.execute("SELECT part FROM namepart")} | {_k(r["surrogate"]) for r in L.db.execute("SELECT surrogate FROM namepart")}


def _name_surrogate(L, value, taken=None):
    """Stand-in for a person's name, part by part, so "Sezgin" and "Sezgin Baba" stay the same person."""
    seed = _name_seed(L)
    taken = _taken(L) if taken is None else taken
    out = []
    for p in re.split(r"([^\W\d_]+)", value):      # every run of letters is a part; "~Aysan", "@mert", "x 'elif'" too
        if len(p) < 2 or not p[0].isalpha():
            out.append(p)
            continue
        fake = _part_surrogate(L, p, taken, seed)
        out.append(fake.lower() if p.islower() else fake.upper() if p.isupper() and len(p) > 1 else fake)
    return "".join(out)


def repair_names(L):
    """Before every apply: a stand-in that is used twice, or that is (or starts with) a real name
    part judged later, is picked again, and every person's stand-in is rebuilt from the parts."""
    for e in L.entities():
        if e["kind"] == "address" and e["surrogate"] != _address_fake(e["value"]):
            L.db.execute("UPDATE entity SET surrogate=? WHERE id=?", (_address_fake(e["value"]), e["id"]))
    people = [e for e in L.entities() if e["kind"] == "person"]
    real = set()
    for e in people:
        real.update(_k(p) for p in re.findall(r"[^\W\d_]{2,}", e["value"]))
    rows = L.db.execute("SELECT part, surrogate FROM namepart").fetchall()
    seen, bad = set(), []
    for part, fake in rows:
        f = _k(fake)
        if f in seen or f in real or _real_prefix(f, real):
            bad.append(part)
        seen.add(f)
    L.db.executemany("DELETE FROM namepart WHERE part=?", [(p,) for p in bad])
    taken = _taken(L) | real
    for e in people:
        fake = _name_surrogate(L, e["value"], taken)
        if fake != e["surrogate"]:
            L.db.execute("UPDATE entity SET surrogate=? WHERE id=?", (fake, e["id"]))
    if N is not None and people:
        # the matcher is the judge of what counts as a leftover, so ask it: no stand-in may be something it would find
        M = N.compile_names([{"value": e["value"], "surrogate": "x", "match": e["match"] or "anywhere"} for e in people])
        for _ in range(4):
            hit = [part for part, fake in L.db.execute("SELECT part, surrogate FROM namepart").fetchall()
                   if M.find(fake) or M.find(fake.lower()) or M.find("ve " + fake + " dedi")]
            if not hit:
                break
            bad += hit
            for part in hit:
                fake = _synth_name(part, taken | {_k(part)}, random.Random("%s%s%d" % (_name_seed(L), part, len(bad))))
                L.db.execute("UPDATE namepart SET surrogate=? WHERE part=?", (fake, part))
                taken.add(_k(fake))
        for e in people:
            fake = _name_surrogate(L, e["value"], taken)
            if fake != e["surrogate"]:
                L.db.execute("UPDATE entity SET surrogate=? WHERE id=?", (fake, e["id"]))
        # other stand-ins (an email keeps its domain, a made-up address) must not carry a judged name either
        final = N.compile_names([{"value": e["value"], "surrogate": e["surrogate"], "match": e["match"] or "anywhere"}
                                 for e in L.entities() if e["kind"] == "person"])
        for e in L.entities():
            if e["kind"] != "person" and e["surrogate"] and M.find(e["surrogate"]):
                L.db.execute("UPDATE entity SET surrogate=? WHERE id=?", (final.sub(e["surrogate"])[0], e["id"]))
    L.db.commit()
    return len(bad)


STREETS = ["Örnek", "Deneme", "Numune", "Sample", "Example", "Placeholder"]


def _address_fake(value):
    """A whole address gets a whole made-up one; a piece ("Gül Sok", "Moda Cad") keeps its last word."""
    words = value.split()
    if any(c.isdigit() for c in value) and len(words) >= 4:
        return ADDRESSES[len(value) % len(ADDRESSES)]
    name = STREETS[sum(map(ord, value)) % len(STREETS)]
    return name + " " + words[-1] if len(words) > 1 else name


def _is_standin(L, value):
    if REDACTED.strip("[]") in value.lower():
        return True
    if L.db.execute("SELECT 1 FROM entity WHERE surrogate=?", (value,)).fetchone():
        return True
    if not STANDINS:                             # nothing but [redacted] is ever written: "Onur" in a chat is a real Onur
        return False
    fakes = {_k(r[0]) for r in L.db.execute("SELECT surrogate FROM namepart")}
    parts = [_k(p) for p in re.findall(r"[^\W\d_]{2,}", value)]
    return bool(parts) and all(p in fakes for p in parts)


def _add_verdict(L, value, typ, match=None, source="judge"):
    if typ == "person":
        value = re.sub(r"['’][^\W\d_]{1,15}$", "", value)      # "Elif'in" is the person "Elif"
    if typ != "not_sensitive" and L.db.execute("SELECT 1 FROM entity WHERE value=?", (value,)).fetchone():
        return                                   # a rule already replaces this exact string
    if typ != "not_sensitive" and _is_standin(L, value):
        return                                   # a judge reading the copy reported one of our own stand-ins
    if typ == "person":
        if not L.entity("person", value):
            L.add_entity("person", value, _name_surrogate(L, value), source, match=match or "anywhere")
    elif typ in ("secret", "address", "handle"):
        add_sure(L, typ, value, source, name="found by judge")
    elif typ == "other_pii":
        add_sure(L, "other", value, source, name="found by judge")


def needs_apply(L):
    at = L.meta("entities_at_apply")
    return at is not None and at != len(L.entities())


def judge():
    """Decision-model judging of every open candidate: no chat model, no tokens."""
    from . import jev
    set_status(phase="judging", progress={"done": 0, "total": 0, "note": "decision model"}, error=None)
    L = ledger()
    lit = Literals([{"value": e["value"], "surrogate": e["surrogate"], "kind": e["kind"]} for e in L.entities() if e["kind"] == "secret"])

    def prog(done, total):
        set_status(progress={"done": done, "total": total, "note": "decision model judging strings"})
        _progress("judge", done, total)

    t = time.time()
    counts, verdicts = jev.judge(L, lit, prog)
    by = Counter()
    for r, typ in verdicts:
        match = "capitalized" if typ == "person" and N is not None and N.is_common_word(r["value"]) else None
        _add_verdict(L, r["value"], typ, match, source="jev")
        L.db.execute("UPDATE candidate SET verdict=? WHERE id=?", (typ, r["id"]))
        by[typ] += 1
    if verdicts:
        L.db.execute("UPDATE chunk SET done=1 WHERE queue='read'")      # the read pass is the chat-model path
    counts.update(verdicts=dict(by), seconds=round(time.time() - t), queues=L.remaining())
    L.meta("judge_counts", counts)
    L.close()
    set_status(phase="scanned", progress=None, judge=counts)
    return counts


def next_batch(queue="candidates", n=40):
    L = ledger()
    batch, items = L.take(queue, n)
    lit = Literals([{"value": e["value"], "surrogate": e["surrogate"], "kind": e["kind"]} for e in L.entities() if e["kind"] == "secret"])
    out = []
    for it in items:
        if queue == "candidates" and it["hint"] == "phrase":
            out.append({"id": str(it["id"]), "value": it["value"], "hint": "phrase"})
        elif queue == "candidates":
            ctx = [lit.sub(c)[0] if it["hint"] != "secret" else c for c in json.loads(it["contexts"] or "[]")[:1 if it["hint"] == "name" else 2]]
            out.append({"id": str(it["id"]), "value": it["value"], "hint": it["hint"], "contexts": ctx})
        else:
            out.append({"id": str(it["id"]), "text": lit.sub(it["text"])[0] if queue == "read" else it["text"]})
    rem = L.remaining()[queue]
    L.close()
    if batch and get_status().get("phase") == "scanned":
        set_status(phase="judging")
    return {"batch_id": batch, "items": out, "remaining": rem}


def submit(batch_id, verdicts=(), found=()):
    L = ledger()
    accepted, rejected = 0, []
    cands = {str(r["id"]): r for r in L.db.execute("SELECT * FROM candidate WHERE batch=?", (batch_id,))}
    chunks = {str(r["id"]): r for r in L.db.execute("SELECT * FROM chunk WHERE batch=?", (batch_id,))}
    if not cands and not chunks:
        L.close()
        return {"accepted": 0, "rejected": [{"id": batch_id, "why": "unknown or expired batch"}]}
    for v in verdicts or ():
        c = cands.get(str(v.get("id")))
        typ = v.get("type")
        if c is None or typ not in ("person", "address", "secret", "handle", "other_pii", "not_sensitive"):
            rejected.append({"id": str(v.get("id")), "why": "not in this batch" if c is None else "unknown type"})
            continue
        _add_verdict(L, c["value"], typ, v.get("match"))
        L.db.execute("UPDATE candidate SET verdict=? WHERE id=?", (typ, c["id"]))
        accepted += 1
    hay = "\n".join([c["value"] + "\n" + (c["contexts"] or "") for c in cands.values()] + [c["text"] for c in chunks.values()])
    hay_json = json.dumps(hay, ensure_ascii=False)
    for f in found or ():
        val, typ = f.get("value") or "", f.get("type")
        if len(val) < 2 or typ not in ("person", "address", "secret", "handle", "other_pii"):
            rejected.append({"value": val[:4], "why": "empty or unknown type"})
        elif val not in hay and val not in hay_json:
            rejected.append({"value": val[:4] + "…", "why": "does not occur literally in this batch"})
        else:
            _add_verdict(L, val, typ, f.get("match"))
            accepted += 1
    L.db.executemany("UPDATE chunk SET done=1 WHERE id=?", [(c["id"],) for c in chunks.values()])
    stale = needs_apply(L)
    L.close()
    if stale and get_status().get("phase") in ("applied", "verified"):
        set_status(phase="judging")              # the copy on disk no longer reflects the ledger: no upload until apply + verify run again
    return {"accepted": accepted, "rejected": rejected}


# ---------------------------------------------------------------- report / upload

def report():
    L = ledger()
    ents = L.entities()
    rotate = Counter()
    for e in ents:
        if e["kind"] == "secret" and (e["hits"] or 0) > 0:
            rotate[e["name"] or "unnamed"] += e["hits"]
    summary = {"found": dict(Counter(e["kind"] for e in ents)), "scan": L.meta("scan_counts"), "apply": L.meta("apply_counts"), "verify": L.meta("verify"),
               "queues": L.remaining(), "errors": (L.meta("scan_errors") or []) + (L.meta("apply_errors") or [])}
    L.close()
    rot = [{"name": k, "where": v} for k, v in rotate.most_common()]
    html = _state("report.html")
    rows = "".join("<tr><td>%s</td><td>%d</td></tr>" % (re.sub(r"[<>&]", "", r["name"]), r["where"]) for r in rot)
    with open(html, "w", encoding="utf-8") as fh:
        fh.write("<!doctype html><meta charset=utf-8><title>member-traces report</title><style>body{font:15px system-ui;max-width:760px;margin:40px auto;padding:0 16px}"
                 "td,th{padding:4px 12px;border-bottom:1px solid #ccc;text-align:left}pre{background:#f4f4f4;padding:12px;overflow:auto}</style>"
                 "<h1>member-traces report</h1><p>Anonymized copy: <code>%s</code></p><h2>Summary</h2><pre>%s</pre>"
                 "<h2>Rotate these</h2><p>These credentials appeared in your traces. They are replaced in the copy, but the originals on your disk still hold them.</p>"
                 "<table><tr><th>Name</th><th>Times seen</th></tr>%s</table>" % (OUT, json.dumps(summary, indent=1, ensure_ascii=False).replace("<", "&lt;"), rows))
    return {"summary": summary, "rotate": rot, "html": html, "out_dir": OUT}


def upload(url=None, label=None):
    import tarfile
    import urllib.request
    st = get_status()
    if st.get("phase") != "verified":
        return {"uploaded": False, "bytes": 0, "where": "", "reason": "not verified yet: run verify until nothing is left"}
    url = url or os.environ.get("MT_UPLOAD_URL")
    if not url:
        from . import jev
        tok = jev.token()
        if not tok:
            return {"uploaded": False, "bytes": 0, "where": "", "reason": "no upload address: run  login  with your exp_live_ token, or pass --url"}
        try:
            url = jev._post(jev.API + "/api/traces/upload-url", tok, {})["url"]      # a one-hour address under the member's own id
        except Exception as e:
            return {"uploaded": False, "bytes": 0, "where": "", "reason": "Exposure gave no upload address: %s" % e}
    tgz = _state("upload.tar.gz")
    with open(os.path.join(OUT, "manifest.json"), "w") as fh:
        json.dump({"label": label, "made": time.time(), "tool": "member-traces", "verify": st.get("verify"), "apply": st.get("apply")}, fh)
    with tarfile.open(tgz, "w:gz", compresslevel=6) as tar:
        tar.add(OUT, arcname="traces")
    size = os.path.getsize(tgz)
    class Counted:                               # the file, reporting how much of it has been sent
        def __init__(self, fh):
            self.fh, self.sent = fh, 0

        def read(self, n=-1):
            b = self.fh.read(n)
            self.sent += len(b)
            _progress("upload", self.sent if b else size, size)
            return b

    with open(tgz, "rb") as raw:
        fh = Counted(raw)
        req = urllib.request.Request(url, data=fh, method="PUT", headers={"Content-Length": str(size), "Content-Type": "application/gzip"})
        with urllib.request.urlopen(req, timeout=3600) as resp:
            code = resp.status
    os.unlink(tgz)
    return {"uploaded": 200 <= code < 300, "bytes": size, "where": url.split("?")[0], "reason": "HTTP %d" % code}
