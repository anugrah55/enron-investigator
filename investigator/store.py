"""In-memory case store: one row per distinct message, every mailbox copy kept.

The same email sits in the sender's Sent folder and in each recipient's inbox,
each with its own doc_id. Counting questions ("how many distinct senders") and
"first email to say X" questions go wrong if copies are counted twice, so the
store groups copies under one canonical message and remembers all doc_ids.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from collections import Counter

from .parse import EmailRecord, Segment, parse_email, segment_body

SCHEMA = """
CREATE TABLE messages (
    mid INTEGER PRIMARY KEY,          -- canonical message id (internal)
    doc_id TEXT NOT NULL,             -- doc_id of the first copy seen
    date_local TEXT, date_utc TEXT,
    from_addr TEXT, from_name TEXT,
    to_addrs TEXT, cc_addrs TEXT, to_names TEXT,
    subject TEXT, subject_norm TEXT,
    body TEXT,
    own_text TEXT,                    -- the part the envelope sender wrote (before any quoted block)
    n_copies INTEGER DEFAULT 1,
    dedup_key TEXT UNIQUE
);
CREATE TABLE copies (
    doc_id TEXT PRIMARY KEY,
    mid INTEGER NOT NULL,
    folder TEXT, origin TEXT
);
CREATE INDEX copies_mid ON copies(mid);
CREATE INDEX messages_date ON messages(date_utc);
CREATE INDEX messages_from ON messages(from_addr);
CREATE VIRTUAL TABLE fts USING fts5(subject, body, from_name, content='messages', content_rowid='mid',
                                    tokenize='porter unicode61');
"""


class CaseStore:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    # ----------------------------------------------------------------- lifecycle
    def reset(self) -> None:
        with self.lock:
            self.db = sqlite3.connect(":memory:", check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.executescript(SCHEMA)
            self.records: dict[str, EmailRecord] = {}     # doc_id -> record (all copies)
            self._segments: dict[int, list[Segment]] = {}
            self.ingested = 0

    def ingest(self, items: list[dict]) -> int:
        n = 0
        with self.lock:
            cur = self.db.cursor()
            for item in items:
                if not item.get("doc_id") or item["doc_id"] in self.records:
                    continue
                rec = parse_email(item)
                self.records[rec.doc_id] = rec
                row = cur.execute("SELECT mid FROM messages WHERE dedup_key=?", (rec.dedup_key,)).fetchone()
                if row:
                    mid = row["mid"]
                    cur.execute("UPDATE messages SET n_copies=n_copies+1 WHERE mid=?", (mid,))
                else:
                    segs = segment_body(rec.body, rec.from_name or rec.from_addr, rec.date_local, rec.subject)
                    cur.execute(
                        "INSERT INTO messages(doc_id,date_local,date_utc,from_addr,from_name,to_addrs,cc_addrs,"
                        "to_names,subject,subject_norm,body,own_text,dedup_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (rec.doc_id, rec.date_local, rec.date_utc, rec.from_addr, rec.from_name,
                         ", ".join(rec.to), ", ".join(rec.cc), rec.to_names, rec.subject,
                         _subject_norm(rec.subject), rec.body, segs[0].text, rec.dedup_key))
                    mid = cur.lastrowid
                    self._segments[mid] = segs
                    cur.execute("INSERT INTO fts(rowid,subject,body,from_name) VALUES (?,?,?,?)",
                                (mid, rec.subject, rec.body, rec.from_name))
                cur.execute("INSERT INTO copies(doc_id,mid,folder,origin) VALUES (?,?,?,?)",
                            (rec.doc_id, mid, rec.folder, rec.origin))
                n += 1
            self.db.commit()
            self.ingested += n
        return n

    # ----------------------------------------------------------------- lookups
    def mid_for(self, doc_id: str) -> int | None:
        row = self.db.execute("SELECT mid FROM copies WHERE doc_id=?", (doc_id.strip(),)).fetchone()
        return row["mid"] if row else None

    def message(self, mid: int) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM messages WHERE mid=?", (mid,)).fetchone()

    def copies(self, mid: int) -> list[sqlite3.Row]:
        return self.db.execute("SELECT doc_id, folder, origin FROM copies WHERE mid=? ORDER BY doc_id", (mid,)).fetchall()

    def segments(self, mid: int) -> list[Segment]:
        if mid not in self._segments:
            m = self.message(mid)
            self._segments[mid] = segment_body(m["body"], m["from_name"] or m["from_addr"], m["date_local"], m["subject"])
        return self._segments[mid]

    def bounds(self) -> dict:
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) n, MIN(date_utc) lo, MAX(date_utc) hi FROM messages WHERE date_utc != ''").fetchone()
            first = self.db.execute("SELECT date_local FROM messages WHERE date_utc=? LIMIT 1", (row["lo"],)).fetchone()
            last = self.db.execute("SELECT date_local FROM messages WHERE date_utc=? LIMIT 1", (row["hi"],)).fetchone()
            origins = Counter(r["origin"] for r in self.db.execute("SELECT origin FROM copies"))
        return {
            "emails_ingested": self.ingested,
            "distinct_messages": row["n"],
            "first_date": first["date_local"] if first else "",
            "last_date": last["date_local"] if last else "",
            "top_mailboxes": [f"{o} ({c})" for o, c in origins.most_common(12)],
        }


def _subject_norm(subject: str) -> str:
    from .parse import normalize_subject
    return normalize_subject(subject)


_FTS_SAFE = re.compile(r'[^\w\s"*\-]')


def fts_query(text: str) -> str:
    """Make a user/LLM query safe for FTS5, keeping order: "quoted phrases", OR / NOT / AND, prefix*."""
    text = text.replace("’", "'")
    parts: list[str] = []
    for m in re.finditer(r'"([^"]*)"|(\bOR\b|\bNOT\b|\bAND\b)|([\w]+\*?)', text):
        phrase, op, word = m.groups()
        if phrase is not None:
            words = re.findall(r"\w+", phrase)
            if words:
                parts.append('"' + " ".join(words) + '"')
        elif op:
            if parts and parts[-1] not in ("OR", "NOT", "AND"):
                parts.append(op)
        elif word:
            star = word.endswith("*")
            w = word.rstrip("*")
            for i, piece in enumerate(re.findall(r"[^\W_]+", w)):
                parts.append(f'"{piece}"' + ("*" if star and i == len(re.findall(r"[^\W_]+", w)) - 1 else ""))
    while parts and parts[-1] in ("OR", "NOT", "AND"):
        parts.pop()
    return " ".join(parts)
