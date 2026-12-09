# Name data sources

Fetched 2026-12-09.

| File | Source | Licence |
|---|---|---|
| `given_tr.txt` (2,994) | Wikidata SPARQL: native labels (P1705) of given-name items (Q202444, Q12308941, Q11879590, Q3409032) with language Turkish (P407 Q256), origin Turkey (P495 Q43) or a Turkish native label; plus given names (P735) of people with Turkish citizenship (P27 Q43) | CC0 |
| `surnames_tr.txt` (6,738) | Wikidata: family names (P734) of people with Turkish citizenship, plus family-name items (Q101352) with language Turkish | CC0 |
| `given_intl.txt` (1,304) | Wikidata: male/female/unisex given-name items with 8+ sitelinks, minus the Turkish list | CC0 |
| `common_words.txt` (~14k) | Top 10,000 English and 5,000 Turkish words of hermitdave/FrequencyWords (2018, OpenSubtitles), lowercased and ASCII-folded; words that are list names were removed unless they are a Wikidata lexeme lemma (English Q1860 / Turkish Q256, CC0); plus lexeme lemmas that equal a list name; plus a few hand-added inflections | CC BY-SA 4.0 (FrequencyWords content); this file is shared under the same licence |
| `standin_*.txt`, `common_word_names.txt`, `not_names.txt` | Hand-written for this project | same as the repo |

Kept only single Latin-script tokens of 2+ letters, NFC. Not used: lists derived from population
registers or leaks (e.g. `trnames`, `philipperemy/name-dataset`).

Queries (endpoint https://query.wikidata.org/sparql, generic User-Agent):

```sparql
SELECT DISTINCT ?name WHERE {
  VALUES ?cls { wd:Q202444 wd:Q12308941 wd:Q11879590 wd:Q3409032 }
  ?item wdt:P31 ?cls .
  { ?item wdt:P407 wd:Q256 } UNION { ?item wdt:P495 wd:Q43 }
  UNION { ?item wdt:P1705 ?nl . FILTER(LANG(?nl) = "tr") }
  ?item wdt:P1705 ?name . }

SELECT DISTINCT ?name WHERE { ?p wdt:P27 wd:Q43 ; wdt:P735 ?item . ?item wdt:P1705 ?name . }
SELECT DISTINCT ?name WHERE { ?p wdt:P27 wd:Q43 ; wdt:P734 ?item . ?item wdt:P1705 ?name . }
SELECT DISTINCT ?name WHERE { ?item wdt:P31 wd:Q101352 ; wdt:P407 wd:Q256 ; wdt:P1705 ?name . }

SELECT DISTINCT ?name WHERE {
  VALUES ?cls { wd:Q12308941 wd:Q11879590 wd:Q3409032 }
  ?item wdt:P31 ?cls ; wikibase:sitelinks ?sl ; wdt:P1705 ?name . FILTER(?sl >= 8) }

SELECT ?lemma WHERE { ?l dct:language wd:Q1860 ; wikibase:lemma ?lemma . }   # and wd:Q256
```
