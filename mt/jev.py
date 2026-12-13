"""The judge without a chat model: a decision model (TypeSafe's System One, "Jev") says what each
candidate string is. It writes no text, answers in about 150 ms, and costs the member no tokens.

Measured on 2,676 strings a Sonnet judge had already labelled (2026-12-13): with "keep a string only
when the model is at least 90% sure it is harmless, replace it otherwise" it kept none of the 800
names and phrases Sonnet had called sensitive, and still kept 91% of the harmless phrases.

What is sent: the string and one line of context, with known secrets already replaced. Never sent:
anything that looks like a credential or an ID number. Those are replaced without asking, because a
random-looking token loses nothing by becoming another random-looking token.

Key: MT_JUDGE_KEY or TYPESAFE_API_KEY, else ~/.config/typesafe/key. MT_JUDGE_URL overrides the address."""
import json
import os
import time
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


def key():
    k = os.environ.get("MT_JUDGE_KEY") or os.environ.get("TYPESAFE_API_KEY")
    if not k:
        try:
            k = open(os.path.join(os.path.expanduser("~"), ".config", "typesafe", "key")).read()
        except OSError:
            k = ""
    return k.strip() or None


def ask(k, value, context):
    """The model's answer {"choice", "probabilities"}, or None after three failed tries."""
    body = json.dumps({"model": "jev-latest", "state": json.dumps({"string": value, "context": context}, ensure_ascii=False), "questions": QUESTION}).encode()
    req = urllib.request.Request(URL, data=body, headers={"Authorization": "Bearer " + k, "Content-Type": "application/json", "User-Agent": "member-traces"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)["answers"]["kind"]
        except Exception:
            time.sleep(1 + 2 * i)
    return None


def decide(answer):
    """Verdict from an answer. No answer, or not sure enough that it is harmless: replace."""
    if not answer:
        return "person"
    p = answer.get("probabilities") or {answer.get("choice"): 1.0}
    if p.get("not_sensitive", 0) >= KEEP:
        return "not_sensitive"
    typ = max(SENSITIVE, key=lambda t: p.get(t, 0))
    return "handle" if typ == "secret" else typ      # these candidates are words, not tokens


def judge(L, lit, progress=lambda done, total: None):
    """Give every open candidate a verdict. `lit` masks known secrets in the context line.
    Returns counts. The caller turns verdicts into ledger entries."""
    k = key()
    rows = [dict(r) for r in L.db.execute("SELECT id, hint, value, contexts FROM candidate WHERE verdict IS NULL")]
    out, asked = [], [r for r in rows if r["hint"] in ("name", "phrase")]
    for r in rows:
        if r["hint"] not in ("name", "phrase"):      # credential- or ID-shaped: never sent anywhere, always replaced
            out.append((r, "secret" if r["hint"] == "secret" else "other_pii"))
    if asked and not k:
        return {"judged": 0, "reason": "no decision-model key"}, []

    def one(r):
        ctx = json.loads(r["contexts"] or "[]")
        return r, decide(ask(k, r["value"], lit.sub(ctx[0])[0][:200] if ctx else None))

    with ThreadPoolExecutor(THREADS) as ex:
        for i, res in enumerate(ex.map(one, asked), 1):
            out.append(res)
            if i % 500 == 0 or i == len(asked):
                progress(i, len(asked))
    return {"judged": len(out), "asked": len(asked)}, out
