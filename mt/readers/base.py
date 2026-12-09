"""What every agent reader provides.

A reader knows where one coding agent keeps its history and how to turn it into JSON records.
It never anonymizes: the engine hands it a `scrub` function and the reader calls it on each record.

To add an agent: create `mt/readers/<agent>.py` with a subclass and a module-level `READER = TheClass`
(or `READERS = [A, B]`). `mt.readers.all_readers()` finds it; no other file needs editing.
"""
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Callable, Iterator, Tuple

# Text kinds a reader may report. "human" = typed by the person, the densest place for names.
KINDS = ("human", "assistant", "thinking", "tool_input", "tool_result", "other")

OPAQUE_KEYS = {"signature", "encrypted_content"}          # unreadable blobs: emptied
BLOB_KEYS = {"data", "base64"}                            # image / file payloads
_B64 = re.compile(r"[A-Za-z0-9+/=_\-\s]+\Z")
_DATA_URI = re.compile(r"data:[\w/+.\-]+;base64,[A-Za-z0-9+/=]{200,}")


def blob_note(s: str) -> str:
    """Placeholder for a payload we cannot read: keeps size and a fingerprint, nothing else."""
    return "[removed: %d chars, sha256 %s]" % (len(s), hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16])


def strip_blobs(v, key=None):
    """Generic structural pass: empty opaque blobs, replace base64 payloads by a placeholder."""
    if isinstance(v, str):
        if key in OPAQUE_KEYS:
            return ""
        if len(v) >= 512 and (key in BLOB_KEYS or len(v) >= 4096) and _B64.match(v):
            return blob_note(v)
        if "base64," in v:
            return _DATA_URI.sub(lambda m: blob_note(m.group(0)), v)
        return v
    if isinstance(v, list):
        return [strip_blobs(x, key) for x in v]
    if isinstance(v, dict):
        return {k: strip_blobs(x, k) for k, x in v.items()}
    return v


def leaves(v) -> Iterator[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from leaves(x)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from leaves(x)


@dataclass
class Source:
    agent: str   # reader name, e.g. "claude-code"
    rel: str     # path inside the export, e.g. "projects/<dir>/<session>.jsonl" (the engine scrubs it too)
    path: str    # where it lives on this machine


class Reader:
    name = "base"

    def __init__(self, home: str):
        self.home = home   # the user's home directory (a parameter so tests can point at a fixture)

    def sources(self) -> Iterator[Source]:
        """Every session file (or database dump unit) this agent has on the machine."""
        return iter(())

    def records(self, src: Source) -> Iterator[dict]:
        """The source as JSON-serialisable records, in order. Default: one JSON object per line."""
        with open(src.path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    yield {"_unparsed": line}

    def structural(self, rec: dict) -> dict:
        """Remove what cannot be anonymized because it cannot be read. Readers may extend this."""
        return strip_blobs(rec)

    def texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        """(kind, text) for every string in an already-structural record. Default: everything is "other"."""
        for s in leaves(rec):
            yield "other", s

    def transform(self, src: Source, scrub: Callable[[dict], dict], out) -> dict:
        """Write the anonymized source to the open text file `out`, one JSON record per line.
        Returns counters. Readers override this when records refer to each other by content hash."""
        n = 0
        for rec in self.records(src):
            out.write(json.dumps(scrub(self.structural(rec)), ensure_ascii=False, separators=(",", ":")) + "\n")
            n += 1
        return {"records": n}
