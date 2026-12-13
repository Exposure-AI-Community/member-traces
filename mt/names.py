"""Person names: find candidates, replace confirmed names with consistent stand-ins.

Turkish-aware: case and possessive suffixes (with or without an apostrophe, incl. consonant
softening), Turkish casing (I/ı, İ/i), ASCII-folded spellings (Cagri for Çağrı) and full names
joined inside identifiers (sezgin.baba, SezginBaba).

Public API (used by the engine): name_candidates, compile_names, NameMatcher, pick_surrogate.
Helpers the engine may also use: is_common_word, name_class, fold.

Nothing is read from disk at import time; the lists under mt/data/ load on first use.
"""
import hashlib
import os
import re
import unicodedata

__all__ = ["name_candidates", "compile_names", "NameMatcher", "pick_surrogate",
           "is_common_word", "name_class", "fold"]

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# ---------------------------------------------------------------------------------------------
# Characters, folding and casing
# ---------------------------------------------------------------------------------------------

_TR_SPECIAL = {"ç": "c", "Ç": "c", "ğ": "g", "Ğ": "g", "ı": "i", "I": "i", "İ": "i",
               "ö": "o", "Ö": "o", "ş": "s", "Ş": "s", "ü": "u", "Ü": "u"}


def _build_fold_table():
    table = {}
    for cp in range(0x250):
        c = chr(cp)
        if c in _TR_SPECIAL:
            table[cp] = _TR_SPECIAL[c]
            continue
        if not c.isalpha():
            continue
        base = unicodedata.normalize("NFD", c)[0]
        low = base.lower()
        if len(low) == 1 and low != c:
            table[cp] = low
    return table


_FOLD_TABLE = _build_fold_table()


def fold(s):
    """Lowercase + strip diacritics, Turkish-aware, one char in -> one char out (Çağrı -> cagri)."""
    return s.translate(_FOLD_TABLE)


def _letter_classes():
    """fold letter -> regex char class of every Latin letter (any case) that folds to it."""
    groups = {}
    for cp in range(0x250):
        c = chr(cp)
        if c.isalpha():
            f = fold(c)
            if len(f) == 1 and "a" <= f <= "z":
                groups.setdefault(f, []).append(c)
    return {f: "[" + "".join(re.escape(c) for c in cs) + "]" for f, cs in groups.items()}


_CLS = _letter_classes()
_UPPERS = "".join(chr(cp) for cp in range(0x41, 0x250) if chr(cp).isupper())
_LOWERS = "".join(chr(cp) for cp in range(0x61, 0x250) if chr(cp).islower())


def tr_lower(s):
    return s.replace("I", "ı").replace("İ", "i").lower()


def tr_upper(s):
    return s.replace("i", "İ").replace("ı", "I").upper()


def tr_cap(s):
    return tr_upper(s[:1]) + tr_lower(s[1:]) if s else s


def _ascii(s):
    """ASCII-fold keeping case: Çağrı -> Cagri, AYDIN -> AYDIN, İPEK -> IPEK."""
    out = []
    for c in s:
        f = _FOLD_TABLE.get(ord(c))
        if f is None:
            out.append(c)
        else:
            out.append(f.upper() if c.isupper() else f)
    return "".join(out)


def _is_ascii(s):
    return all(ord(c) < 128 for c in s)


def _casing(surface):
    """'lower' | 'upper' | 'cap' for the letters of surface."""
    letters = [c for c in surface if c.isalpha()]
    if not letters:
        return "cap"
    if all(c.islower() for c in letters):
        return "lower"
    if len(letters) > 1 and all(c.isupper() for c in letters):
        return "upper"
    return "cap"


def _apply_case(surface, standin):
    kind = _casing(surface)
    if kind == "lower":
        return tr_lower(standin)
    if kind == "upper":
        return tr_upper(standin)
    return standin[:1] + standin[1:]


# ---------------------------------------------------------------------------------------------
# Turkish morphology: class of a name and the suffixes it can take
# ---------------------------------------------------------------------------------------------

_VOWEL_CLASS = {"a": "a", "ı": "a", "â": "a", "e": "e", "i": "e", "î": "e", "o": "o", "u": "o",
                "û": "o", "ö": "ö", "ü": "ö"}
_SOFTEN = {"p": "b", "ç": "c", "t": "d", "k": "ğ"}
_UNSOFTEN = {"b": "p", "c": "ç", "d": "t", "ğ": "k", "g": "k"}
# Arabic loans with a palatal l take front suffixes: Kemal'e, Hilal'i.
_FRONT_EXCEPTIONS = {"kemal", "cemal", "celal", "hilal", "nihal", "bilal", "iclal", "meral",
                     "kemalettin", "celalettin", "hayal"}


def name_class(name):
    """(vowel class, ending) of a single name; the stand-in must share it to take the same suffix.
    vowel class: 'a' (a ı), 'e' (e i), 'o' (o u), 'ö' (ö ü). ending: 'V' vowel, 'T' softening
    voiceless (p ç t k), 'S' other voiceless (f h s ş), 'Z' voiced consonant."""
    low = tr_lower(name.split()[-1]) if name.strip() else ""
    vc = "e"
    for c in reversed(low):
        v = _VOWEL_CLASS.get(c)
        if v is None:
            b = unicodedata.normalize("NFD", c)[0]
            v = _VOWEL_CLASS.get(b)
        if v:
            vc = v
            break
    if fold(low) in _FRONT_EXCEPTIONS:
        vc = "e"
    last = low[-1:] if low else ""
    base = unicodedata.normalize("NFD", last)[0] if last else ""
    if last in _VOWEL_CLASS or base in _VOWEL_CLASS:
        end = "V"
    elif last in "pçtk":
        end = "T"
    elif last in "fhsş":
        end = "S"
    else:
        end = "Z"
    return vc, end


def _suffixes(cls):
    """All suffix strings (Turkish spelling) a stem of this class takes without an apostrophe."""
    vc, end = cls
    A = "a" if vc in ("a", "o") else "e"
    I = {"a": "ı", "e": "i", "o": "u", "ö": "ü"}[vc]
    D = "t" if end in ("T", "S") else "d"
    C = "ç" if end in ("T", "S") else "c"
    v = end == "V"
    s = {
        ("y" if v else "") + I,            # accusative
        ("y" if v else "") + A,            # dative
        D + A, D + A + "n",                # locative, ablative
        ("n" if v else "") + I + "n",      # genitive
        ("y" if v else "") + "l" + A,      # instrumental (Ahmetle, Dorayla)
        ("s" if v else "") + I,            # 3sg possessive
        ("" if v else I) + "m",            # 1sg possessive
        ("" if v else I) + "m" + I + "z",  # 1pl possessive
        D + I + "r",                       # copula
        D + A + "ki",                      # Ahmetteki
        C + I + "m", C + I + "ğ" + I + "m",  # Ayşecim, Sezginciğim
        "gil", "giller", "gile", "gilde", "gilden", "gilin",
    }
    L = "l" + A + "r"
    I2 = "ı" if A == "a" else "i"
    s |= {L, L + I2, L + A, L + "d" + A, L + "d" + A + "n", L + I2 + "n", L + "l" + A}
    return s


_ALL_CLASSES = [(vc, e) for vc in "aeoö" for e in "VTSZ"]
_SUF_BY_CLASS = {c: frozenset(fold(x) for x in _suffixes(c)) for c in _ALL_CLASSES}
_ALL_SUFFIXES = frozenset().union(*_SUF_BY_CLASS.values())


def _suffix_ok(cls, suffix_fold, softened):
    if suffix_fold not in _SUF_BY_CLASS[cls]:
        return False
    if softened:
        return suffix_fold[:1] in "aeiou"
    return True


# ---------------------------------------------------------------------------------------------
# Data, loaded lazily
# ---------------------------------------------------------------------------------------------

_cache = {}


def _read(name):
    path = os.path.join(_DATA, name)
    with open(path, encoding="utf-8") as h:
        return [unicodedata.normalize("NFC", ln.strip()) for ln in h
                if ln.strip() and not ln.startswith("#")]


def _lists():
    if "lists" not in _cache:
        given = _read("given_tr.txt")
        sur = _read("surnames_tr.txt")
        intl = _read("given_intl.txt")
        common = {fold(x) for x in _read("common_word_names.txt")}
        _cache["lists"] = {
            "given": {fold(x) for x in given},
            "surname": {fold(x) for x in sur},
            "intl": {fold(x) for x in intl},
            "common": common,
        }
    return _cache["lists"]


def is_common_word(name):
    """True when the name is also an ordinary Turkish or English word (Deniz, Can, Will, Rose)."""
    f = fold(name.strip())
    return f in _lists()["common"] or len(f) <= 2


def _name_keys():
    if "names" not in _cache:
        L = _lists()
        names = L["given"] | L["surname"] | L["intl"]
        common = L["common"] | {n for n in names if len(n) <= 2}
        tr_names = frozenset(n for n in L["given"] | L["surname"] if n not in common)
        _cache["names"] = (frozenset(names), frozenset(common), tr_names)
    return _cache["names"]


def _pools():
    """{kind: {class: [names]}} for kind in given_tr, surname_tr, given_intl, surname_intl."""
    if "pools" not in _cache:
        common = _lists()["common"]
        pools = {}
        for kind in ("given_tr", "surname_tr", "given_intl", "surname_intl"):
            b = {}
            for n in _read("standin_%s.txt" % kind):
                f = fold(n)
                if f in common or f in _FRONT_EXCEPTIONS:
                    continue
                b.setdefault(name_class(n), []).append(n)
            pools[kind] = b
        # Wider fallback buckets from the Wikidata lists (real but common names).
        for kind, fname in (("given_wide", "given_tr.txt"), ("surname_wide", "surnames_tr.txt")):
            b = {}
            for n in _read(fname):
                f = fold(n)
                if f in common or len(f) < 3 or "-" in n:
                    continue
                b.setdefault(name_class(n), []).append(n)
            pools[kind] = b
        _cache["pools"] = pools
    return _cache["pools"]


# ---------------------------------------------------------------------------------------------
# name_candidates
# ---------------------------------------------------------------------------------------------

_LETTER_CHARS = "".join(c for c in map(chr, range(0x41, 0x250)) if c.isalpha())
_LETTER = "A-Za-z" + "".join(c for c in map(chr, range(0xC0, 0x250)) if c.isalpha())
# A token is a maximal run of Latin letters. No lookbehind and no apostrophe part on purpose:
# both defeat the regex engine's fast scan, and greedy matching already starts at run starts.
_TOKEN_RE = re.compile("[%s]{2,}" % _LETTER)
_CAMEL_RE = re.compile(r"[%s][%s]+" % (re.escape(_UPPERS), re.escape(_LOWERS)))
_CAPS_RUN_RE = re.compile(
    r"[{U}][{L}]+(?: [{U}][{L}]+){{1,2}}(?![^\W_])".format(
        U=re.escape(_UPPERS), L=re.escape(_LOWERS)))
_tok_cache = {}


def _wordsets():
    """(common words, never-a-name words), folded. Common words: top English and Turkish words by
    frequency plus dictionary lemmas that equal a name (page, same, server, kim, bir)."""
    if "words" not in _cache:
        _cache["words"] = (frozenset(_read("common_words.txt")) | _lists()["common"],
                           frozenset(_read("not_names.txt")))
    return _cache["words"]


def _is_common(f, common):
    """Folded word is a common word, also as a simple English inflection (docs, vitals, likes,
    stored, finding)."""
    if f in common:
        return True
    for end, add in (("s", ""), ("es", ""), ("ies", "y"), ("ed", ""), ("ed", "e"), ("ing", ""),
                     ("ing", "e")):
        if f.endswith(end) and len(f) > len(end) + 2 and f[:-len(end)] + add in common:
            return True
    return False


def _split_suffix(w, f, names):
    """Relative end of the name stem when w is a Turkish name plus an apostrophe-less suffix."""
    n = len(f)
    for k in range(n - 1, 2, -1):
        suf = f[k:]
        if suf not in _ALL_SUFFIXES:
            continue
        stem = f[:k]
        for s, soft in ((stem, False), (stem[:-1] + fold(_UNSOFTEN.get(stem[-1], "")), True)):
            if soft and stem[-1] not in _UNSOFTEN:
                continue
            if s in names and _suffix_ok(name_class(tr_lower(w[:k - 1]) + s[-1]), suf, soft):
                return k
    return 0


def _analyze_word(w):
    """Name-list hits in one letter run: tuple of (rel start, rel end, needs_context).
    needs_context: a weak hit (common word, or shorter than 4 letters) that only counts where it
    is capitalised and not at the start of a sentence; the caller checks the position.
    Rules: lowercase / ALL-CAPS runs count only when the whole run is a strong list name;
    suffix stripping (Sezgine) only on capitalised runs; camelCase humps only when strong."""
    names, _, tr_names = _name_keys()
    common, never = _wordsets()
    f = fold(w)
    if f in never:
        return ()
    cap = w[0].isupper() and w[1:].islower()
    if f in names:
        if len(f) < 3:  # Ay, Su, Al: far more often a fragment than a person
            return ()
        weak = _is_common(f, common) or len(f) < 4
        if weak:
            return ((0, len(w), True),) if cap else ()
        return ((0, len(w), False),)
    if cap and len(f) >= 5 and not _is_common(f, common):
        k = _split_suffix(w, f, tr_names)
        if k:
            stem = f[:k]
            return ((0, k, stem in common or k < 4),)
    if len(w) <= 40 and not w[1:].islower() and not w.isupper():
        out = []
        for m in _CAMEL_RE.finditer(w):
            p = fold(m.group())
            if p in names and p not in common and p not in never and len(p) >= 4:
                out.append(m.span() + (False,))
        return tuple(out)
    return ()


def _analyze(tok):
    r = _tok_cache.get(tok)
    if r is None:
        if len(tok) > 40:  # base64, hashes: no name runs this long
            return ()
        r = _analyze_word(tok)
        if len(_tok_cache) > 1_000_000:
            _tok_cache.clear()
        _tok_cache[tok] = r
    return r


def _occurrences(text, toks):
    """(start, end, token) of every whole-token occurrence (not inside a longer letter run).
    Few tokens: one C-speed str.find pass each. Many: one tokenizer pass with set lookups."""
    if len(toks) > 24:
        # toks are whole _TOKEN_RE tokens of this text, so one tokenizer pass finds them all.
        # (Compiling a regex of them per string was 2/3 of the redaction time on real sessions.)
        return [(m.start(), m.end(), m.group()) for m in _TOKEN_RE.finditer(text) if m.group() in toks]
    find = text.find
    n = len(text)
    out = []
    for tok in toks:
        L = len(tok)
        i = find(tok)
        while i >= 0:
            e = i + L
            if not (i and text[i - 1].isalpha()) and not (e < n and text[e].isalpha()):
                out.append((i, e, tok))
            i = find(tok, e)
    return out


_TITLES = {"mr", "mrs", "ms", "dr", "prof", "doc", "av", "sn", "st"}
_OPEN_QUOTES = "\"“‘'«(["


def _sentence_initial(text, start):
    """True at the start of a sentence or line: start of text, after . ! ? : or a newline, a list
    bullet or an opening quote. 'Dr. Can' is not sentence-initial."""
    i = start - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    if i < 0 or text[i] in "\r\n":
        return True
    ch = text[i]
    if ch in "!?:":
        return True
    if ch == ".":
        j = i
        while j > 0 and text[j - 1].isalpha():
            j -= 1
        return fold(text[j:i]) not in _TITLES
    if ch in _OPEN_QUOTES:
        return True
    if ch in "-*•+>#":
        j = i - 1
        while j >= 0 and text[j] in " \t-*•+>#":
            j -= 1
        return j < 0 or text[j] in "\r\n"
    return False


_LOW = "".join(c for c in _LETTER_CHARS if c.islower())
_UP = "".join(c for c in _LETTER_CHARS if c.isupper())
# Capitalised words of 5+ letters (may carry an apostrophe-less suffix: Sezgine) and tokens with a
# camelCase hump; everything else is decided by one C-level set intersection with _forms().
_CAPWORD_RE = re.compile("[%s][%s]{4,}" % (_UP, _LOW))
_HUMP_RE = re.compile("[%s]([%s][%s]{3,})(?![%s])" % (_LOW, _UP, _LOW, _LOW))


def _forms():
    """{surface: analysis} for every casing / ASCII spelling of every list name that is a hit."""
    if "forms" not in _cache:
        L = _lists()
        forms = {}
        for fname in ("given_tr.txt", "surnames_tr.txt", "given_intl.txt"):
            for nm in _read(fname):
                for v in {tr_lower(nm), nm.lower(), tr_cap(nm), tr_upper(nm), nm.upper(), nm}:
                    for x in (v, _ascii(v)):
                        if x not in forms and _TOKEN_RE.fullmatch(x):
                            r = _analyze_word(x)
                            if r:
                                forms[x] = r
        _cache["forms"] = forms
    return _cache["forms"]


def _glued(text, s, e):
    """A digit, underscore or slash touches the span: an identifier or base64 fragment."""
    return (s > 0 and (text[s - 1].isdigit() or text[s - 1] in "_/+=")) or \
        (e < len(text) and (text[e].isdigit() or text[e] in "_/+="))


def name_candidates(text):
    """Spans that might be person names: (surface, start, end). The span is the name stem, without
    a case suffix (Sezgin'e -> 'Sezgin'). Sources: list names (lowercase or ALL-CAPS only when the
    whole word is a list name that is not a common word; capitalised also with a suffix, Sezgine;
    common-word and short names only capitalised and not sentence-initial), camelCase humps, and
    runs of 2-3 capitalised words unless every word is a common word and no list name (The
    Quick Brown, Pull Request, Claude Code)."""
    found = []
    analyze = _analyze
    forms = _forms()
    # membership tests, not set.intersection(dict): that walks the whole 30k-entry dict on every call
    hits = {t: forms[t] for t in set(_TOKEN_RE.findall(text)) if t in forms}
    capw = set(_CAPWORD_RE.findall(text))
    for t in capw.difference(forms):
        r = analyze(t)
        if r and not r[0][2] and r[0][0] == 0:
            hits[t] = r
    # Strong capitalised names glued to a following hump or preceded by lowercase (SezginBaba,
    # mySezginHelper): matched as humps.
    humps = {h for h in capw.union(_HUMP_RE.findall(text))
             if h in forms and not forms[h][0][2] and forms[h][0][1] == len(h)}
    if hits:
        for s, e, tok in _occurrences(text, hits):
            for a, b, ctx in hits[tok]:
                if ctx and (_sentence_initial(text, s + a) or _glued(text, s + a, s + b)):
                    continue
                found.append((text[s + a:s + b], s + a, s + b))
    if humps:
        rx = re.compile("(?:%s)(?![%s])" % (_trie_regex(humps, literal=True), _LOW))
        for m in rx.finditer(text):
            s = m.start()
            if not (s and text[s - 1].isupper()):
                found.append((m.group(), s, m.end()))
        found = list(set(found))
    common, never = _wordsets()
    names = _name_keys()[0]
    for m in _CAPS_RUN_RE.finditer(text):
        s = m.start()
        if s and text[s - 1].isalnum():
            continue
        run = m.group()
        if all(fold(w) in never or (_is_common(fold(w), common) and fold(w) not in names)
               for w in run.split()):
            continue
        found.append((run, s, m.end()))
    found.sort(key=lambda t: (t[1], -t[2]))
    return iter(found)


# ---------------------------------------------------------------------------------------------
# compile_names / NameMatcher
# ---------------------------------------------------------------------------------------------

_SPACE = "\x00"   # fold-key placeholder for whitespace between parts of a full name
_JOIN = "\x01"    # fold-key placeholder for an optional identifier separator (. _ -)
_SEP_RE = re.compile(r"[\s._\-]+")


def _trie_regex(keys, literal=False):
    trie = {}
    for k in keys:
        node = trie
        for ch in k:
            node = node.setdefault(ch, {})
        node[""] = True

    def piece(ch):
        if ch == _SPACE:
            return r"\s+"
        if ch == _JOIN:
            return r"[._\-]?"
        if not literal and ch in _CLS:
            return _CLS[ch]
        return re.escape(ch)

    def emit(node):
        run = []                       # unbranched stretch in a loop: a very long token must not recurse once per letter
        while len(node) == 1 and "" not in node:
            (ch, node), = node.items()
            run.append(piece(ch))
        if run:
            return "".join(run) + emit(node)
        alts = [piece(ch) + emit(child) for ch, child in sorted(node.items()) if ch != ""]
        if not alts:
            return ""
        body = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        if "" in node:
            return "(?:" + body + ")?"
        return body

    pat = emit(trie)
    return pat or "(?!)"


_NAME_LIKE = re.compile(r"[^\W\d_]+")
_HONORIFICS = ("hanım", "hanim", "bey", "abi", "abla", "hoca", "efendi", "bay", "bayan", "usta")
# Capitalised anyway, so the capital is no evidence of a person: a hit needs _person_context.
_CALENDAR = frozenset(fold(w) for w in (
    "January February March April May June July August September October November December "
    "Monday Tuesday Wednesday Thursday Friday Saturday Sunday "
    "Ocak Şubat Mart Nisan Mayıs Haziran Temmuz Ağustos Eylül Ekim Kasım Aralık "
    "Pazartesi Salı Çarşamba Perşembe Cuma Cumartesi Pazar").split())
_ADDRESS_WORDS = frozenset(fold(w) for w in (
    "ask tell from with to cc thanks thank hi hello hey dear ping by "
    "sor söyle sevgili merhaba selam teşekkürler sağol").split())


_CALENDAR = {fold(w) for w in ("may march april june august january february july september october november december "
                                "monday tuesday wednesday thursday friday saturday sunday "
                                "ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık "
                                "pazartesi salı çarşamba perşembe cuma cumartesi pazar").split()}


_GLUED_TITLES = {fold(w) for w in ("bey", "hanım", "abi", "abla", "hoca", "hocam", "usta")}


class NameMatcher:
    def __init__(self, entries):
        self.entries = []
        w_keys, c_keys, j_keys, m_keys = {}, {}, {}, {}
        self._entry_words = set()
        self._full_name_words = set()        # words seen inside a judged full name (Ada Sarp): surely a person's
        for idx, e in enumerate(entries):
            value = unicodedata.normalize("NFC", e["value"].strip())
            surrogate = unicodedata.normalize("NFC", e["surrogate"].strip())
            mode = e.get("match", "anywhere")
            parts = value.split()
            sparts = surrogate.split()
            if not parts or not sparts:
                continue
            fparts = [fold(p) for p in parts]
            cls = name_class(parts[-1])
            self.entries.append((value, parts, sparts, mode, cls))
            for p in fparts:
                self._entry_words.add(p)
            multi = len(parts) > 1
            if multi:
                self._full_name_words.update(fparts)
            if mode == "capitalized":
                for form in {" ".join(tr_cap(p) for p in parts),
                             " ".join(_ascii(tr_cap(p)) for p in parts), value}:
                    c_keys.setdefault(form.replace(" ", _SPACE), idx)
            else:
                k = _SPACE.join(fparts)
                w_keys.setdefault(k, (idx, False))
                last = parts[-1]
                if name_class(last)[1] == "T":
                    soft = _SPACE.join(fparts[:-1] + [fold(last[:-1] + _SOFTEN[tr_lower(last[-1])])])
                    w_keys.setdefault(soft, (idx, True))
                if not multi and len(fparts[0]) >= 5:
                    j_keys.setdefault(fparts[0], idx)
            if multi:
                m_keys.setdefault(_JOIN.join(fparts), idx)
        self._w = {k.replace(_SPACE, ""): v for k, v in w_keys.items()}
        self._c = {k.replace(_SPACE, " "): v for k, v in c_keys.items()}
        self._j = {k.replace(_JOIN, ""): v for k, v in j_keys.items()}
        self._m = {k.replace(_JOIN, ""): v for k, v in m_keys.items()}
        suf = "|".join(_trie_regex([s]) for s in sorted(_ALL_SUFFIXES, key=lambda s: (-len(s), s)))
        nb = r"(?![^\W_])"
        alts = [
            # Full names joined in identifiers first (sezgin.baba must not become kerem.baba).
            r"(?P<m>%s)" % _trie_regex(m_keys),
            r"(?<![^\W_])(?P<w>%s)(?:(?P<wa>['’][^\W\d_]{1,15})|(?P<ws>%s))?%s"
            % (_trie_regex(w_keys), suf, nb),
            r"(?<![^\W_])(?P<c>%s)(?P<ca>['’][^\W\d_]{1,15})?%s"
            % (_trie_regex(c_keys, literal=True), nb),
            r"(?P<j>%s)" % _trie_regex(j_keys),
        ]
        self._re = re.compile("|".join(alts)) if self.entries else None
        # Prefilter: folded keys (and first parts of full names) a token may start with.
        starts = set(self._w) | {fold(k) for k in self._c} | set(self._j) | set(self._m)
        starts |= {e[1][0] and fold(e[1][0]) for e in self.entries if len(e[1]) > 1}
        self._starts = {k.replace(" ", "") for k in starts if k}
        self._lens = sorted({len(k) for k in self._starts})
        self._relevant = {}

    def _token_starts(self, tok):
        """Offsets inside a token where a match may begin (token start, camelCase humps), or ()."""
        r = self._relevant.get(tok)
        if r is None:
            out = []
            f = fold(tok)
            offs = [0] + [i for i in range(1, len(tok)) if tok[i].isupper() and tok[i - 1].islower()]
            for o in offs:
                if any(f[o:o + k] in self._starts for k in self._lens if o + k <= len(f)):
                    out.append(o)
            r = tuple(out)
            if len(self._relevant) > 500_000:
                self._relevant.clear()
            self._relevant[tok] = r
        return r

    def _scan(self, text):
        """Resolved matches in text order: (match, (idx, stem start, stem end, suffix, softened))."""
        if self._re is None:
            return
        rel = {}
        for t in set(_TOKEN_RE.findall(text)):
            r = self._token_starts(t)
            if r:
                rel[t] = r
        if not rel:
            return
        positions = sorted({s + o for s, _, tok in _occurrences(text, rel) for o in rel[tok]})
        last = 0
        match = self._re.match
        for pos in positions:
            if pos < last:
                continue
            m = match(text, pos)
            if m is None:
                continue
            r = self._resolve(m)
            if r is None:
                continue
            last = m.end()
            yield m, r

    # -- helpers ------------------------------------------------------------------------------

    def _person_before(self, text, start):
        """The word before addresses or names a person: ask May, cc May, @May, thanks May."""
        if start and text[start - 1] == "@":
            return True
        i = start - 1
        while i >= 0 and text[i] in " \t":
            i -= 1
        j = i
        while j >= 0 and text[j].isalpha():
            j -= 1
        w = fold(text[j + 1:i + 1])
        return w in _ADDRESS_WORDS or w in _TITLES or w in self._entry_words

    def _mid_sentence(self, text, start, end):
        """A capital letter where no sentence starts is a name: `ask Sarp`, `"Sarp"`. At a sentence
        start it proves nothing (Can you, Deniz is calm), and a month or weekday is never a person."""
        if fold(text[start:end]) in _CALENDAR:
            return False
        if text[end:end + 2] in ("'s", "\u2019s"):       # Onur's: a possessive is a person wherever it stands
            return True
        j = start - 1
        while j >= 0 and text[j] in " \t":
            j -= 1
        if j < 0 or text[j] in ".!?\n\r:;-*#>|([{":
            return False                         # first word of a sentence, line, list item or heading
        if text[j] in "\"'\u201c\u2018`":          # opens a quote: "Can I?" is a sentence, "Sarp" alone is a label
            return text[end:end + 3].lstrip("\\")[:1] in ("\"", "'", "\u201d", "\u2019", "`")
        return True

    def _person_context(self, text, start, end):
        """Something next to a capitalized match marks it as a person: a comma or colon after it
        (Can, bakar mısın), a following judged name, list name or honorific (Can Yılmaz, Deniz
        Hanım), or an addressing word or title before it (ask May, Dr. Can)."""
        if self._person_before(text, start):
            return True
        names = _name_keys()[0]
        if end < len(text) and text[end] in ",:":
            return True
        if re.match(r" [A-ZÇĞİÖŞÜ]\.", text[end:end + 3]):   # Deniz Y.: a surname initial
            return True
        m = _NAME_LIKE.match(text, end + 1) if end < len(text) and text[end] == " " else None
        if m:
            w = m.group()
            f = fold(w)
            if f in self._entry_words:
                return True
            if f.startswith(tuple(fold(h) for h in _HONORIFICS)):
                return True
            if w[0].isupper() and (f in names or _analyze_word(w)):
                return True
        return False

    def _resolve(self, m):
        """(entry index, stem start, stem end, suffix text, softened) or None."""
        text = m.string
        if m.group("w") is not None:
            stem = m.group("w")
            key = _SEP_RE.sub("", fold(stem))
            hit = self._w.get(key)
            if hit is None:
                return None
            idx, softened = hit
            cls = self.entries[idx][4]
            ws = m.group("ws")
            if ws and _suffix_ok(cls, fold(ws), softened):
                base = fold(self.entries[idx][1][-1])
                if stem[:1].islower() and base not in (_lists()["given"] if softened else _name_keys()[2]):
                    return None                  # maxim+um, serd+e: a lowercase word takes a suffix as a name only when it is a Turkish list name (ahmedin)
                whole = (stem + ws).lower()
                last = whole.split()[-1]              # Hugging Fac + e: the last word spells "face"
                if whole in _wordsets()[0] or whole in _wordsets()[1] or (last != whole and last in _wordsets()[0]):
                    return None                  # tim + e is the word "time", not Tim'e
                return idx, m.start("w"), m.end("w"), ws, softened
            if not ws and not softened:
                return idx, m.start("w"), m.end("w"), m.group("wa") or "", False
            # Not a valid inflection: a long "anywhere" name is still replaced as a substring.
            jdx = self._j.get(key)
            rest = re.match(r"[^\W\d_]*", text[m.end("w"):]).group()
            if jdx is not None and not softened and (not rest or rest[0].isupper() or fold(rest) in _GLUED_TITLES):
                return jdx, m.start("w"), m.end("w"), (m.group("wa") or ""), False
            return None
        if m.group("c") is not None:
            idx = self._c.get(_SEP_RE.sub(" ", m.group("c")))
            if idx is None:
                return None
            s, e = m.start("c"), m.end("c")
            ca = m.group("ca") or ""
            if not self._person_context(text, s, e) and not self._mid_sentence(text, s, e):
                if fold(m.group("c")) in _CALENDAR:
                    return None  # in May we ship, 15 Nisan'da: a month needs person evidence
                if not ca and _sentence_initial(text, s) and not self._person_before(text, s) and fold(m.group("c")) not in self._full_name_words:
                    return None
            return idx, s, e, ca, False
        g = "m" if m.group("m") is not None else "j"
        idx = (self._m if g == "m" else self._j).get(_SEP_RE.sub("", fold(m.group(g))))
        if idx is None:
            return None
        if True:
            # A name inside an identifier (ahmet_42, userAhmet, elif.yilmaz), never a piece of a longer
            # word: "result" holds Resul, "berkeley" Berke, "claude-security" the cut-off title "Claude Secur".
            a, b = m.start(g), m.end(g)
            left = a == 0 or not text[a - 1].isalpha() or (text[a - 1].islower() and text[a].isupper())
            right = b == len(text) or not text[b].isalpha() or (text[b].isupper() and text[b - 1].islower())
            if left and not right and g == "j":      # sezginbey, elifhoca: glued to a form of address
                right = fold(re.match(r"[^\W\d_]*", text[b:]).group()) in _GLUED_TITLES
            if not (left and right):
                return None
        return idx, m.start(g), m.end(g), "", False

    def _render(self, idx, surface, softened, ctx_ident):
        value, parts, sparts, mode, cls = self.entries[idx]
        # Split the surface into the value's parts (fold is 1:1, so lengths line up).
        pieces, seps, pos = [], [], 0
        for i, p in enumerate(parts):
            if i:
                sm = re.match(r"[\s._\-]*", surface[pos:])
                seps.append(sm.group())
                pos += sm.end()
            n = len(p)
            pieces.append(surface[pos:pos + n])
            pos += n
        sp = list(sparts)
        if len(sp) != len(pieces):
            # Part counts differ (the engine normally keeps them equal): fit the stand-in's parts
            # into the name's slots, the surplus joined into the last slot.
            k = len(pieces)
            joiner = "" if ctx_ident else " "
            sp = sparts[:k - 1] + [joiner.join(sparts[k - 1:])]
            sp += [sparts[-1]] * (k - len(sp))
        out = []
        for i, (piece, s) in enumerate(zip(pieces, sp)):
            if softened and i == len(pieces) - 1 and s and tr_lower(s[-1]) in _SOFTEN:
                lc = _SOFTEN[tr_lower(s[-1])]
                s = s[:-1] + (tr_upper(lc) if s[-1].isupper() else lc)
            r = _apply_case(piece, s)
            if _is_ascii(piece) and (not _is_ascii(value) or ctx_ident
                                     or (_casing(piece) == "upper" and "i" in tr_lower(parts[i]))):
                r = _ascii(r)
            out.append(r)
            if i < len(seps):
                out.append(seps[i])
        return "".join(out)

    @staticmethod
    def _ident_context(text, s, e):
        """True when the match sits inside an identifier, path, email or URL."""
        before = text[s - 1] if s > 0 else " "
        after = text[e] if e < len(text) else " "
        if before.isalnum() or before in "_/@\\" or after.isalnum() or after in "_@/\\":
            return True
        if before in ".-" and s > 1 and text[s - 2].isalnum():
            return True
        return after in ".-" and e + 1 < len(text) and text[e + 1].isalnum()

    # -- public -------------------------------------------------------------------------------

    def find(self, text):
        return [(r[1], r[2], self.entries[r[0]][0]) for _, r in self._scan(text)]

    def sub(self, text):
        out, last, count = [], 0, 0
        for m, (idx, s, e, suffix, softened) in self._scan(text):
            ctx = m.group("j") is not None or m.group("m") is not None \
                or self._ident_context(text, m.start(), m.end())
            out.append(text[last:s])
            out.append(self._render(idx, text[s:e], softened, ctx))
            out.append(suffix)
            last = m.end()
            count += 1
        if not count:
            return text, 0
        out.append(text[last:])
        return "".join(out), count


def compile_names(entries):
    return NameMatcher(entries)


# ---------------------------------------------------------------------------------------------
# pick_surrogate
# ---------------------------------------------------------------------------------------------

def _rank(seed, value, candidates):
    return sorted(candidates, key=lambda c: hashlib.sha256(
        seed + b"\x00" + value.encode("utf-8") + b"\x00" + c.encode("utf-8")).digest())


def _part_kind(part, position, nparts):
    L = _lists()
    f = fold(part)
    intl = f in L["intl"] and f not in L["given"] and f not in L["surname"]
    if nparts > 1:
        surname = position == nparts - 1
    else:
        surname = f in L["surname"] and f not in L["given"] and f not in L["intl"]
    return ("surname" if surname else "given"), intl


def pick_surrogate(value, taken, seed):
    """A stand-in for value (a given name, a surname, or a full name of 2-3 parts): deterministic
    for (value, seed, taken); each part keeps the original part's suffix class; never the input,
    never a name or name part that is in taken."""
    if isinstance(seed, str):
        seed = seed.encode("utf-8")
    value = unicodedata.normalize("NFC", value.strip())
    parts = value.split()
    if not parts:
        raise ValueError("empty name")
    banned = set()
    for t in taken:
        ft = fold(t)
        banned.add(" ".join(ft.split()))
        banned.update(ft.split())
    banned.update(fold(p) for p in parts)
    banned.add(fold(value))
    pools = _pools()
    out = []
    for i, part in enumerate(parts):
        kind, intl = _part_kind(part, i, len(parts))
        cls = name_class(part)
        order = (["%s_intl" % kind] if intl else []) + ["%s_tr" % kind, "%s_wide" % kind]
        chosen = None
        for pool in order:
            cands = [c for c in pools[pool].get(cls, []) if fold(c) not in banned
                     and fold(c) not in {fold(x) for x in out}]
            if cands:
                chosen = _rank(seed, value + "|" + str(i), cands)[0]
                break
        if chosen is None:
            # Same vowel class, any ending: the suffix may read slightly off, but no name leaks.
            for pool in order:
                cands = [c for cl, cs in sorted(pools[pool].items()) if cl[0] == cls[0]
                         for c in cs if fold(c) not in banned]
                if cands:
                    chosen = _rank(seed, value + "|" + str(i), cands)[0]
                    break
        if chosen is None:
            raise ValueError("no stand-in left for %r" % value)
        out.append(chosen)
    result = " ".join(out)
    return result
