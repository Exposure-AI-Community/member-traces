"""The judge without a chat model: a decision model (TypeSafe's System One, "Jev") says what each
candidate string is. It writes no text, answers in about 150 ms, and costs the member no tokens.

Measured on 2,676 strings a Sonnet judge had already labelled (2026-12-13): with "keep a string only
when the model is at least 90% sure it is harmless, replace it otherwise" it kept none of the 800
names and phrases Sonnet had called sensitive, and still kept 91% of the harmless phrases.

What is sent: the string and one line of context, with known secrets already replaced. Never sent:
anything that looks like a credential or an ID number. Those are replaced without asking, because a
random-looking token loses nothing by becoming another random-looking token.

Members reach it through Exposure with their own exp_live_ token (`login` stores it); the model key
stays on Exposure's server. Whoever holds a model key (MT_JUDGE_KEY, TYPESAFE_API_KEY or
~/.config/typesafe/key) is asked directly instead."""
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = os.environ.get("MT_JUDGE_URL") or "https://api.typesafe.ai/v1/systemone"
KEEP = 0.90          # least probability of "not sensitive" at which a string stays as it is
THREADS = 24
SENSITIVE = ("person", "address", "handle", "other_pii", "secret")
QUESTION = {"kind": {
    "type": "choice",
    "instructions": "A string found in a developer's coding-agent transcripts, with a line of context when there is one. What is the string?",
    "criteria": {
        "person": "A real individual's given name, surname, nickname or full name (colleague, client, student, friend, the developer), also inside an email, username or path.",
        "address": "A postal or street address, a neighbourhood or a precise home location.",
        "secret": "A credential that grants access: password, API key, token, private key, connection string with a password.",
        "handle": "A private person's account name that is not a real name.",
        "other_pii": "A phone number, national ID, IBAN, licence plate or similar identifier of a person.",
        "not_sensitive": "Anything else: product, library, company, organization, place used as a place, title, heading, UI label, code identifier, model name, public figure, fictional or example character, hash, UUID, placeholder.",
    }}}


from .secrets import plausible

API = (os.environ.get("MT_API") or "https://exposureai.org").rstrip("/")
BATCH = 64


def _home():
    return os.environ.get("MT_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share", "member-traces")


def token():
    """The member's own Exposure token (exp_live_...): MT_TOKEN, else the file `login` wrote."""
    t = os.environ.get("MT_TOKEN")
    if not t:
        try:
            t = open(os.path.join(_home(), "token")).read()
        except OSError:
            t = ""
    return t.strip() or None


def key():
    """A direct decision-model key, for whoever has one. Members use `token()` instead."""
    k = os.environ.get("MT_JUDGE_KEY") or os.environ.get("TYPESAFE_API_KEY")
    if not k:
        try:
            k = open(os.path.join(os.path.expanduser("~"), ".config", "typesafe", "key")).read()
        except OSError:
            k = ""
    return k.strip() or None


def available():
    return bool(token() or key())


def _post(url, bearer, payload, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Authorization": "Bearer " + bearer, "Content-Type": "application/json", "User-Agent": "member-traces"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ask(k, value, context):
    """Direct: the model's answer {"choice", "probabilities"}, or None after three failed tries."""
    for i in range(3):
        try:
            return _post(URL, k, {"model": "jev-latest", "state": json.dumps({"string": value, "context": context}, ensure_ascii=False), "questions": QUESTION}, 20)["answers"]["kind"]
        except Exception:
            time.sleep(1 + 2 * i)
    return None


def ask_many(tok, items):
    """Through Exposure with the member's token: [{"string", "context"}] in, one answer (or None) each."""
    for i in range(4):
        try:
            return _post(API + "/api/traces/judge", tok, {"items": items})["answers"]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError("Exposure refused the token (HTTP %d): run  login  again with a valid exp_live_ token" % e.code)
            time.sleep(float(e.headers.get("Retry-After") or 2) if e.code == 429 else 1 + 2 * i)
        except Exception:
            time.sleep(1 + 2 * i)
    return [None] * len(items)


def decide(answer, keep=KEEP):
    """Verdict from an answer. No answer, or not sure enough that it is harmless: replace."""
    if not answer:
        return "person"
    p = answer.get("probabilities") or {answer.get("choice"): 1.0}
    if p.get("not_sensitive", 0) >= keep:
        return "not_sensitive"
    typ = max(SENSITIVE, key=lambda t: p.get(t, 0))
    # these candidates are words: "secret" and "ID number" are the model hedging, and the name matcher
    # (case, Turkish suffixes, capital-only for dictionary words) is the careful way to replace a word
    return typ if typ in ("person", "address", "handle") else "person"


def _keep_for(value):
    """How sure "harmless" must be. A lone dictionary word, or a lone word from no name list, is
    rarely a person: the model's own best guess decides. A listed name or a run of words: 90%."""
    try:
        from . import names as N
        forms, (common, not_names) = N._forms(), N._wordsets()
    except Exception:
        return KEEP
    if " " in value.strip():
        return KEEP
    low = value.lower()
    return 0.5 if (low in common or low in not_names or value not in forms) else KEEP


def judge(L, lit, progress=lambda done, total: None):
    """Give every open candidate a verdict. `lit` masks known secrets in the context line.
    Returns counts. The caller turns verdicts into ledger entries."""
    tok, k = token(), key()
    rows = [dict(r) for r in L.db.execute("SELECT id, hint, value, contexts FROM candidate WHERE verdict IS NULL")]
    out, asked = [], [r for r in rows if r["hint"] in ("name", "phrase")]
    for r in rows:
        if r["hint"] not in ("name", "phrase"):      # credential- or ID-shaped: never sent anywhere
            # replaced when it looks like a credential; "token requirement", "key: generation" are words, kept
            out.append((r, ("secret" if plausible(r["value"], True) else "not_sensitive") if r["hint"] == "secret" else "other_pii"))
    if asked and not (tok or k):
        return {"judged": 0, "reason": "no token: run  login  first"}, []

    def item(r):
        ctx = json.loads(r["contexts"] or "[]")
        return {"string": r["value"], "context": lit.sub(ctx[0])[0][:200] if ctx else None}

    if tok:                                           # batches through Exposure
        chunks = [asked[i:i + BATCH] for i in range(0, len(asked), BATCH)]
        work = lambda ch: [(r, decide(a, _keep_for(r["value"]))) for r, a in zip(ch, ask_many(tok, [item(r) for r in ch]))]
        threads = 6
    else:                                             # one string a call, straight to the model
        chunks = [[r] for r in asked]
        work = lambda ch: [(ch[0], decide(ask(k, **{"value": item(ch[0])["string"], "context": item(ch[0])["context"]}), _keep_for(ch[0]["value"])))]
        threads = THREADS
    done = 0
    with ThreadPoolExecutor(threads) as ex:
        for res in ex.map(work, chunks):
            out.extend(res)
            done += len(res)
            if done % 512 < len(res) or done == len(asked):
                progress(done, len(asked))
    return {"judged": len(out), "asked": len(asked), "via": "exposure" if tok else "direct"}, out
