"""The ledger: every sensitive value found on this machine and the stand-in it gets.
One SQLite file under MT_HOME, readable only by its owner. It never leaves the machine."""
import json
import os
import sqlite3
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS entity(id INTEGER PRIMARY KEY, kind TEXT, value TEXT, surrogate TEXT, match TEXT, source TEXT, name TEXT, hits INTEGER DEFAULT 0, UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS candidate(id INTEGER PRIMARY KEY, hint TEXT, value TEXT UNIQUE, count INTEGER, human INTEGER DEFAULT 0, contexts TEXT, verdict TEXT, batch TEXT, batch_at REAL);
CREATE TABLE IF NOT EXISTS chunk(id INTEGER PRIMARY KEY, queue TEXT, text TEXT, done INTEGER DEFAULT 0, batch TEXT, batch_at REAL);
CREATE TABLE IF NOT EXISTS namepart(part TEXT PRIMARY KEY, surrogate TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS cand_open ON candidate(verdict, batch);
"""
BATCH_TTL = 1800   # a batch nobody answered goes back into the queue after 30 minutes


class Ledger:
    def __init__(self, path):
        new = not os.path.exists(path)
        self.db = sqlite3.connect(path, timeout=60)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if new:
            os.chmod(path, 0o600)

    def close(self):
        self.db.commit()
        self.db.close()

    def meta(self, k, v=None):
        if v is None:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return json.loads(r[0]) if r else None
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v)))
        self.db.commit()

    def entity(self, kind, value):
        return self.db.execute("SELECT * FROM entity WHERE kind=? AND value=?", (kind, value)).fetchone()

    def add_entity(self, kind, value, surrogate, source, name=None, match=None, hits=0):
        self.db.execute("INSERT OR IGNORE INTO entity(kind,value,surrogate,match,source,name,hits) VALUES(?,?,?,?,?,?,?)",
                        (kind, value, surrogate, match, source, name, hits))
        if hits:
            self.db.execute("UPDATE entity SET hits=MAX(hits,?) WHERE kind=? AND value=?", (hits, kind, value))

    def entities(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM entity")]

    def add_candidate(self, hint, value, count, human, contexts):
        self.db.execute("INSERT INTO candidate(hint,value,count,human,contexts) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(value) DO UPDATE SET count=count+excluded.count, human=MAX(human,excluded.human)",
                        (hint, value, count, human, json.dumps(contexts, ensure_ascii=False)))

    def add_chunk(self, queue, text):
        self.db.execute("INSERT INTO chunk(queue,text) VALUES(?,?)", (queue, text))

    def take(self, queue, n):
        """Reserve up to n open items of a queue under a new batch id."""
        now = time.time()
        batch = uuid.uuid4().hex[:12]
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")   # parallel judges must never get the same items
        if queue == "candidates":
            # one kind per batch: bare phrases come 300 at a time without context, the rest 120 with a line each
            top = self.db.execute("SELECT hint FROM candidate WHERE verdict IS NULL AND (batch IS NULL OR batch_at < ?) ORDER BY (hint='phrase'), human DESC, (hint='secret') DESC, count DESC LIMIT 1",
                                  (now - BATCH_TTL,)).fetchone()
            phrase = bool(top) and top[0] == "phrase"
            rows = self.db.execute("SELECT id FROM candidate WHERE verdict IS NULL AND (batch IS NULL OR batch_at < ?) AND (hint='phrase') = ? ORDER BY human DESC, (hint='secret') DESC, count DESC LIMIT ?",
                                   (now - BATCH_TTL, int(phrase), n * 7 if phrase else n * 3)).fetchall()
            self.db.executemany("UPDATE candidate SET batch=?, batch_at=? WHERE id=?", [(batch, now, r[0]) for r in rows])
            items = [dict(r) for r in self.db.execute("SELECT id,hint,value,contexts FROM candidate WHERE batch=?", (batch,))]
        else:
            rows = self.db.execute("SELECT id FROM chunk WHERE queue=? AND done=0 AND (batch IS NULL OR batch_at < ?) LIMIT ?", (queue, now - BATCH_TTL, n)).fetchall()
            self.db.executemany("UPDATE chunk SET batch=?, batch_at=? WHERE id=?", [(batch, now, r[0]) for r in rows])
            items = [dict(r) for r in self.db.execute("SELECT id,text FROM chunk WHERE batch=?", (batch,))]
        self.db.commit()
        return (batch if items else None), items

    def remaining(self):
        now = time.time() - BATCH_TTL
        q = {"candidates": self.db.execute("SELECT COUNT(*) FROM candidate WHERE verdict IS NULL AND (batch IS NULL OR batch_at < ?)", (now,)).fetchone()[0]}
        for name in ("read", "audit"):
            q[name] = self.db.execute("SELECT COUNT(*) FROM chunk WHERE queue=? AND done=0 AND (batch IS NULL OR batch_at < ?)", (name, now)).fetchone()[0]
        return q
