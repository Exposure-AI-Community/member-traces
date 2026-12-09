import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mt import names  # noqa: E402
from mt.names import compile_names, name_candidates, name_class, pick_surrogate  # noqa: E402


def matcher(*triples):
    return compile_names([{"value": v, "surrogate": s, "match": m} for v, s, m in triples])


def sub(m, text):
    return m.sub(text)[0]


class ApostropheSuffixes(unittest.TestCase):
    def test_four_vowel_classes(self):
        # a/ı, e/i, o/u, ö/ü, each with a stand-in of the same class.
        m = matcher(("Dora", "Fatma", "anywhere"), ("Sezgin", "Kerem", "anywhere"),
                    ("Tuğrul", "Onur", "anywhere"), ("Ömür", "Gönül", "anywhere"))
        self.assertEqual(sub(m, "Dora'nın kodu"), "Fatma'nın kodu")
        self.assertEqual(sub(m, "Sezgin'e sor"), "Kerem'e sor")
        self.assertEqual(sub(m, "Tuğrul'un PR'ı"), "Onur'un PR'ı")
        self.assertEqual(sub(m, "Ömür'ün notu"), "Gönül'ün notu")
        self.assertEqual(sub(m, "Sezgin’in dalı"), "Kerem’in dalı")  # typographic apostrophe

    def test_picked_standin_takes_the_same_suffix(self):
        for value in ("Dora", "Sezgin", "Tuğrul", "Ömür", "Ahmet", "Burak", "Ayşe", "Yusuf"):
            s = pick_surrogate(value, {value}, b"seed")
            self.assertEqual(name_class(s), name_class(value), (value, s))

    def test_english_possessive_kept(self):
        m = matcher(("Sezgin", "Kerem", "anywhere"))
        self.assertEqual(sub(m, "Sezgin's branch"), "Kerem's branch")


class NoApostrophe(unittest.TestCase):
    def setUp(self):
        self.m = matcher(("Sezgin", "Kerem", "anywhere"), ("Dora", "Fatma", "anywhere"),
                         ("Ahmet", "Mehmet", "anywhere"), ("Burak", "Murat", "anywhere"),
                         ("Zeynep", "Ahmet", "anywhere"))

    def test_plain_suffixes(self):
        self.assertEqual(sub(self.m, "sezgine sor"), "kereme sor")
        self.assertEqual(sub(self.m, "doranın kodu"), "fatmanın kodu")
        self.assertEqual(sub(self.m, "doraya yaz"), "fatmaya yaz")
        self.assertEqual(sub(self.m, "ahmetle konuştum"), "mehmetle konuştum")
        self.assertEqual(sub(self.m, "sezginler geldi"), "keremler geldi")
        self.assertEqual(sub(self.m, "ahmette kaldı"), "mehmette kaldı")

    def test_softened_consonants(self):
        self.assertEqual(sub(self.m, "ahmedin kodu"), "mehmedin kodu")     # t -> d
        self.assertEqual(sub(self.m, "burağa sor"), "murada sor")          # k -> ğ, stand-in t -> d
        self.assertEqual(sub(self.m, "zeynebin notu"), "ahmedin notu")     # p -> b
        self.assertEqual(sub(self.m, "ahmetin kodu"), "mehmetin kodu")     # unsoftened also typed

    def test_wrong_harmony_is_not_a_suffix(self):
        m = matcher(("Dora", "Fatma", "anywhere"))
        self.assertEqual(sub(m, "dorade balığı"), "dorade balığı")

    def test_softened_stem_alone_is_left(self):
        self.assertEqual(sub(self.m, "Ahmed geldi"), "Ahmed geldi")


class CapitalizedMode(unittest.TestCase):
    def setUp(self):
        self.m = matcher(("Can", "Cem", "capitalized"), ("Deniz", "Selin", "capitalized"))

    def test_lookalike_words_untouched(self):
        text = "Canada, Candan, Denizli, deniz kenarı, can sıkıntısı, CAN bus"
        self.assertEqual(sub(self.m, text), text)

    def test_names_replaced(self):
        self.assertEqual(sub(self.m, "dün Can geldi"), "dün Cem geldi")
        self.assertEqual(sub(self.m, "Can'a sor"), "Cem'a sor")  # stand-in class is the caller's job
        self.assertEqual(sub(self.m, "Can Yılmaz geldi"), "Cem Yılmaz geldi")
        self.assertEqual(sub(self.m, "Deniz'e yaz"), "Selin'e yaz")

    def test_sentence_initial_ordinary_word(self):
        for text in ("Can you fix this?", "Done. Can we ship it?", "- Can be empty",
                     "Deniz kenarında oturduk.", "\"Can I?\" he asked"):
            self.assertEqual(sub(self.m, text), text, text)
        m = matcher(("Will", "Paul", "capitalized"), ("Mark", "Hugo", "capitalized"))
        for text in ("Will this work", "Mark it done", "ok. Will it?"):
            self.assertEqual(sub(m, text), text, text)
        self.assertEqual(sub(m, "ask Will about it"), "ask Paul about it")

    def test_calendar_words_need_person_evidence(self):
        m = matcher(("May Ellison", "Ada Furkan", "anywhere"), ("May", "Ada", "capitalized"),
                    ("Nisan", "Seda", "capitalized"))
        for text in ("Sentence about the month: in May we ship.", "in May we ship",
                     "15 Nisan'da değil, Nisan sonunda"):
            self.assertEqual(sub(m, text), text, text)
        self.assertEqual(sub(m, "Nisan Hanım'a sor"), "Seda Hanım'a sor")
        self.assertEqual(sub(m, "ask May to rotate it"), "ask Ada to rotate it")
        self.assertEqual(sub(m, "May Ellison should"), "Ada Furkan should")
        self.assertEqual(sub(m, "May, can you"), "Ada, can you")
        self.assertEqual(sub(m, "cc @May"), "cc @Ada")

    def test_sentence_initial_person(self):
        self.assertEqual(sub(self.m, "Can, şuna bakar mısın"), "Cem, şuna bakar mısın")
        self.assertEqual(sub(self.m, "Deniz Hanım onayladı"), "Selin Hanım onayladı")
        self.assertEqual(sub(self.m, "Deniz hoca dedi ki"), "Selin hoca dedi ki")
        self.assertEqual(sub(self.m, "Can Deniz ile"), "Cem Selin ile")
        self.assertEqual(sub(self.m, "Dr. Can geldi"), "Dr. Cem geldi")


class Casing(unittest.TestCase):
    def test_dotted_dotless_round_trip(self):
        m = matcher(("İsmail", "Kerim", "anywhere"), ("Işıl", "Aydın", "anywhere"))
        self.assertEqual(sub(m, "İSMAİL'İN"), "KERİM'İN")
        self.assertEqual(sub(m, "ismail geldi"), "kerim geldi")
        self.assertEqual(sub(m, "İsmail geldi"), "Kerim geldi")
        self.assertEqual(sub(m, "IŞIL'IN"), "AYDIN'IN")
        self.assertEqual(sub(m, "ışıl geldi"), "aydın geldi")
        self.assertEqual(sub(m, "ISMAIL said"), "KERIM said")  # English upper-casing: ASCII out

    def test_ascii_folded_input(self):
        m = matcher(("Çağrı", "Sıla", "anywhere"), ("Güneş", "Gönül", "capitalized"))
        self.assertEqual(sub(m, "Cagri'ya sor"), "Sila'ya sor")
        self.assertEqual(sub(m, "cagriya sor"), "silaya sor")
        self.assertEqual(sub(m, "ÇAĞRI"), "SILA")
        self.assertEqual(sub(m, "Çağrı'nın"), "Sıla'nın")
        self.assertEqual(sub(m, "çağrının"), "sılanın")
        self.assertEqual(sub(m, "dün Gunes geldi"), "dün Gonul geldi")


class JoinedFullNames(unittest.TestCase):
    def setUp(self):
        self.m = matcher(("Sezgin Baba", "Kerem Aydın", "anywhere"),
                         ("Sezgin", "Kerem", "anywhere"), ("Baba", "Aydın", "capitalized"))

    def test_forms(self):
        cases = {
            "mail sezginbaba@gmail.com": "mail keremaydin@gmail.com",
            "sezgin.baba@exposure.org": "kerem.aydin@exposure.org",
            "/Users/sezgin_baba/src": "/Users/kerem_aydin/src",
            "class SezginBaba:": "class KeremAydin:",
            "SEZGIN_BABA_TOKEN": "KEREM_AYDIN_TOKEN",
            "Sezgin Baba'ya yaz": "Kerem Aydın'ya yaz",
            "SEZGİN BABA": "KEREM AYDIN",
            "/Users/sezgin/": "/Users/kerem/",
            "sezgin_dev": "kerem_dev",
            "sezginbey": "kerembey",
        }
        for text, want in cases.items():
            self.assertEqual(sub(self.m, text), want, text)

    def test_find_reports_spans(self):
        text = "hi Sezgin, see sezgin.baba@x.org"
        found = self.m.find(text)
        self.assertEqual([(text[s:e], v) for s, e, v in found],
                         [("Sezgin", "Sezgin"), ("sezgin.baba", "Sezgin Baba")])

    def test_short_value_not_substring(self):
        m = matcher(("Ali", "Can", "anywhere"))
        self.assertEqual(sub(m, "alibaba kalibre ali_dev"), "alibaba kalibre can_dev")

    def test_count_and_pure(self):
        text = "Sezgin, sezgine, SEZGİN'İN. Other text stays: 123 {x: 1}"
        a = self.m.sub(text)
        self.assertEqual(a, self.m.sub(text))
        self.assertEqual(a[1], 3)
        self.assertTrue(a[0].endswith("Other text stays: 123 {x: 1}"))


class PickSurrogate(unittest.TestCase):
    def test_deterministic(self):
        for v in ("Sezgin Baba", "Dora", "Ahmet Yılmaz", "Ayşe Nur Kaya", "John"):
            self.assertEqual(pick_surrogate(v, set(), b"k"), pick_surrogate(v, set(), b"k"))
            self.assertEqual(len(pick_surrogate(v, set(), b"k").split()), len(v.split()))

    def test_seed_changes_choice(self):
        picks = {pick_surrogate("Sezgin Baba", set(), s) for s in (b"a", b"b", b"c", b"d", b"e")}
        self.assertGreater(len(picks), 1)

    def test_taken_and_never_input(self):
        first = pick_surrogate("Ahmet", set(), b"k")
        taken = {"Ahmet", first, "Mehmet Öz"}
        second = pick_surrogate("Ahmet", taken, b"k")
        self.assertNotEqual(second, first)
        self.assertNotIn(names.fold(second), {names.fold(t) for t in taken})
        full = pick_surrogate("Sezgin Baba", {"Sezgin Baba", "Kerem Aydın", "Kerem", "Aydın"}, b"k")
        for part in full.split():
            self.assertNotIn(names.fold(part), {"sezgin", "baba", "kerem", "aydin"})

    def test_taken_exhausts_bucket_without_leaking(self):
        taken = set()
        for _ in range(60):
            s = pick_surrogate("Dora", taken | {"Dora"}, b"k")
            self.assertNotIn(s, taken)
            self.assertNotEqual(s, "Dora")
            taken.add(s)


class Candidates(unittest.TestCase):
    def test_sources(self):
        text = "Bugün Sezgin'e ve Doraya yazdım. John Smith reviewed it; dün Ahmedin kodu, ahmet."
        got = {s for s, _, _ in name_candidates(text)}
        for want in ("Sezgin", "Dora", "John Smith", "Ahmed", "ahmet"):
            self.assertIn(want, got)

    def test_lookalikes_need_capital(self):
        got = {s for s, _, _ in name_candidates("time else server deniz can will")}
        self.assertEqual(got, set())

    def test_ordinary_words_are_not_candidates(self):
        text = "the page has the same origin as live server usage; parse it and begin"
        self.assertEqual(list(name_candidates(text)), [])
        text = "per key top said under edit job day kim bir claude tim sam mine tea"
        self.assertEqual(list(name_candidates(text)), [])

    def test_real_names_still_found(self):
        for text, want in (("sezgin'e sor", "sezgin"), ("Sezgine yaz", "Sezgin"),
                           ("ask Kerem about it", "Kerem"), ("dün Can geldi", "Can")):
            self.assertIn(want, {s for s, _, _ in name_candidates(text)}, text)

    def test_common_word_runs_dropped(self):
        for run in ("Business Platform", "Core Web Vitals", "Google Docs", "Research Scientist",
                    "Join For Free", "Claude Code", "Anthropic Bedrock Console"):
            text = "see the %s page" % run
            self.assertNotIn(run, {s for s, _, _ in name_candidates(text)}, run)
        for run in ("Haolei Xu", "Mollie Pathman", "Kath Xu", "Caferağa Mah", "John Smith"):
            text = "see %s today" % run
            self.assertIn(run, {s for s, _, _ in name_candidates(text)}, run)

    def test_weak_names_not_at_sentence_start(self):
        self.assertEqual(list(name_candidates("Can you fix this?")), [])
        self.assertEqual(list(name_candidates("Will this work")), [])

    def test_spans_point_into_text(self):
        text = "x Sezgin'in y Ayşe z"
        for s, a, b in name_candidates(text):
            self.assertEqual(text[a:b], s)


class Timing(unittest.TestCase):
    def test_five_megabytes(self):
        rnd = random.Random(7)
        words = ("the function returns a value and the tests pass now " * 3).split()
        words += ["Sezgin'e", "doranın", "ahmedin", "Canada", "def", "self.x", "{\"k\": 1}",
                  "SezginBaba", "/Users/sezgin/", "Can", "Deniz", "kodu", "yazdım", "çağrı"]
        parts, size = [], 0
        while size < 5_000_000:
            w = rnd.choice(words)
            parts.append(w)
            size += len(w) + 1
        text = " ".join(parts)
        t = time.perf_counter()
        n = sum(1 for _ in name_candidates(text))
        t_cand = time.perf_counter() - t
        entries = [{"value": "Sezgin Baba", "surrogate": "Kerem Aydın", "match": "anywhere"},
                   {"value": "Sezgin", "surrogate": "Kerem", "match": "anywhere"},
                   {"value": "Can", "surrogate": "Cem", "match": "capitalized"}]
        for i, g in enumerate(sorted(names._lists()["given"])[:3000]):
            entries.append({"value": g.capitalize(), "surrogate": "Ali", "match": "anywhere"})
        m = compile_names(entries)
        t = time.perf_counter()
        out, k = m.sub(text)
        t_sub = time.perf_counter() - t
        sys.stderr.write("\n[timing] 5 MB: candidates %.2fs (%d), sub %.2fs (%d) with %d entries\n"
                         % (t_cand, n, t_sub, k, len(entries)))
        self.assertGreater(n, 0)
        self.assertGreater(k, 0)
        self.assertLess(t_cand, 5.0)
        self.assertLess(t_sub, 8.0)


if __name__ == "__main__":
    unittest.main()
