"""Investigation tools the model calls. Each returns compact plain text.

All tools read only the emails ingested since the last /reset.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from .store import CaseStore, fts_query

MAX_OUT = 7000  # characters per tool result


def _clip(text: str, n: int = MAX_OUT) -> str:
    return text if len(text) <= n else text[:n] + f"\n…[truncated {len(text) - n} chars; narrow the query or page]"


def _day(date_local: str) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}", date_local or "")
    return m.group(0) if m else ""


def _who(row) -> str:
    name = row["from_name"] or ""
    return f"{name} <{row['from_addr']}>" if name and name.lower() != row["from_addr"] else row["from_addr"]


def _phrase_regex(text: str, regex: bool) -> re.Pattern:
    if regex:
        return re.compile(text, re.I | re.S)
    words = text.split()
    return re.compile(r"\s+".join(re.escape(w) for w in words), re.I)


def _date_filter(after: str | None, before: str | None) -> tuple[str, list]:
    clauses, params = [], []
    if after:
        clauses.append("substr(m.date_local,5,10) >= ?")
        params.append(after[:10])
    if before:
        clauses.append("substr(m.date_local,5,10) <= ?")
        params.append(before[:10])
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


_WORD = re.compile(r"[a-z0-9][a-z0-9&'\-]*[a-z0-9]|[a-z0-9]")


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance with early exit once it exceeds limit."""
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = i
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev = cur
    return prev[-1]


class Toolbox:
    def __init__(self, store: CaseStore) -> None:
        self.store = store

    # --------------------------------------------------------------- search
    def search(self, query: str, after: str | None = None, before: str | None = None,
               sender: str | None = None, limit: int = 10) -> str:
        limit = max(1, min(int(limit or 10), 25))
        q = fts_query(query)
        if not q:
            return "Empty query."
        extra, params = _date_filter(after, before)
        if sender:
            extra += " AND (m.from_addr LIKE ? OR m.from_name LIKE ?)"
            params += [f"%{sender}%", f"%{sender}%"]
        sql = ("SELECT m.*, snippet(fts, 1, '«', '»', ' … ', 28) AS snip, bm25(fts, 4.0, 1.0, 1.0) AS score "
               "FROM fts JOIN messages m ON m.mid = fts.rowid WHERE fts MATCH ?" + extra +
               " ORDER BY score LIMIT ?")
        mode = "all terms"
        with self.store.lock:
            try:
                rows = self.store.db.execute(sql, [q, *params, limit]).fetchall()
                if len(rows) < 3 and " OR " not in q and len(re.findall(r'"[^"]*"\*?|\S+', q)) > 1:
                    terms = [t for t in re.findall(r'"[^"]*"\*?|\S+', q) if t not in ("AND", "NOT", "OR")]
                    q_or = " OR ".join(terms)
                    rows = self.store.db.execute(sql, [q_or, *params, limit]).fetchall()
                    mode = "any term (no message had all terms)"
            except sqlite3.OperationalError as e:
                return f"Search syntax error: {e}. Use plain words or \"quoted phrases\"."
        if not rows:
            return f"No messages match {q!r} with those filters."
        out = [f"{len(rows)} best matches for {q} [{mode}], best first:"]
        for r in rows:
            snip = re.sub(r"\s+", " ", r["snip"] or "")[:320]
            out.append(f"- {r['doc_id']} | {r['date_local']} | {_who(r)} | Subject: {r['subject'][:90]} "
                       f"| copies:{r['n_copies']}\n    {snip}")
        return _clip("\n".join(out))

    # --------------------------------------------------------------- exact
    def _hits(self, text: str, regex: bool, after: str | None, before: str | None, field: str = "both"):
        try:
            pat = _phrase_regex(text, regex)
        except re.error as e:
            raise ValueError(f"Bad regex: {e}")
        extra, params = _date_filter(after, before)
        with self.store.lock:
            rows = self.store.db.execute(
                "SELECT m.* FROM messages m WHERE 1=1" + extra + " ORDER BY m.date_utc", params).fetchall()
        hits = []
        for r in rows:
            in_subject = bool(pat.search(r["subject"] or "")) if field in ("both", "subject") else False
            m = pat.search(r["body"] or "") if field in ("both", "body") else None
            if not (in_subject or m):
                continue
            where = []
            if in_subject:
                where.append("subject")
            if m:
                for seg in self.store.segments(r["mid"]):
                    if seg.start <= m.start() < max(seg.end, seg.start + 1) or (seg.index == 0 and m.start() < seg.end):
                        if seg.index == 0:
                            where.append("body, written by the sender")
                        else:
                            fb = f", forwarded by {seg.forwarded_by}" if seg.forwarded_by else ""
                            where.append(f"body, inside quoted block #{seg.index} ({seg.kind}) "
                                         f"by {seg.author or '?'} dated {seg.date or '?'}{fb}")
                        break
                else:
                    where.append("body")
            ctx = ""
            if m:
                body = r["body"]
                ctx = re.sub(r"\s+", " ", body[max(0, m.start() - 110): m.end() + 110])
            hits.append((r, "; ".join(where), ctx))
        return hits

    def find_exact(self, text: str, regex: bool = False, after: str | None = None, before: str | None = None,
                   field: str = "both", limit: int = 40) -> str:
        limit = max(1, min(int(limit or 40), 80))
        try:
            hits = self._hits(text, regex, after, before, field)
        except ValueError as e:
            return str(e)
        if not hits:
            return f"No message contains {text!r} (case-insensitive, whitespace/line-breaks ignored) with those filters."
        senders = {h[0]["from_addr"] for h in hits}
        copies = sum(h[0]["n_copies"] for h in hits)
        out = [f"{len(hits)} distinct messages ({copies} mailbox copies) contain {text!r}; "
               f"{len(senders)} distinct envelope senders. Chronological (sender's local time):"]
        for r, where, ctx in hits[:limit]:
            out.append(f"- {r['date_local']} | {r['doc_id']} | {_who(r)} | Subj: {r['subject'][:70]} | "
                       f"copies:{r['n_copies']} | found in: {where}\n    …{ctx}…")
        if len(hits) > limit:
            out.append(f"[{len(hits) - limit} more not shown; the last one is dated {hits[-1][0]['date_local']}]")
        return _clip("\n".join(out), 9000)

    def count_senders(self, text: str, regex: bool = False, after: str | None = None,
                      before: str | None = None) -> str:
        try:
            hits = self._hits(text, regex, after, before)
        except ValueError as e:
            return str(e)
        if not hits:
            return f"No message contains {text!r}."
        per = defaultdict(lambda: {"names": set(), "msgs": 0, "authored": 0, "first": None, "docs": []})
        for r, where, _ in hits:
            p = per[r["from_addr"]]
            p["names"].add(r["from_name"] or "")
            p["msgs"] += 1
            p["authored"] += 1 if ("written by the sender" in where or "subject" in where) else 0
            p["first"] = p["first"] or r["date_local"]
            if len(p["docs"]) < 3:
                p["docs"].append(r["doc_id"])
        rows = sorted(per.items(), key=lambda kv: (-kv[1]["msgs"], kv[0]))
        n_auth = sum(1 for _, p in rows if p["authored"])
        out = [f"{len(hits)} distinct messages contain {text!r}. Distinct envelope sender addresses: {len(rows)} "
               f"({n_auth} of them have it in the subject or in text they wrote themselves; the rest only inside "
               f"quoted/forwarded blocks). Check for one person using two addresses before counting people.",
               "address | display name(s) | messages | in own text/subject | first | example doc_ids"]
        for addr, p in rows:
            out.append(f"- {addr} | {'; '.join(sorted(n for n in p['names'] if n))[:60]} | {p['msgs']} | "
                       f"{p['authored']} | {p['first']} | {', '.join(p['docs'])}")
        return _clip("\n".join(out), 9000)

    # --------------------------------------------------------------- read
    def read_email(self, doc_id: str, offset: int = 0, max_chars: int = 6000) -> str:
        mid = self.store.mid_for(doc_id)
        if mid is None:
            return f"No email with doc_id {doc_id!r} in this case."
        m = self.store.message(mid)
        copies = self.store.copies(mid)
        segs = self.store.segments(mid)
        body = m["body"] or ""
        # insert segment markers
        parts, last = [], 0
        for s in segs[1:]:
            parts.append(body[last:s.start])
            fb = f"; forwarded by {s.forwarded_by}" if s.forwarded_by else ""
            parts.append(f"\n⟦quoted block #{s.index}: {s.kind}; author: {s.author or '?'}; "
                         f"date: {s.date or '?'}; subject: {s.subject or '?'}{fb}⟧\n")
            last = s.start
        parts.append(body[last:])
        marked = "".join(parts)
        offset = max(0, int(offset or 0))
        max_chars = max(500, min(int(max_chars or 6000), 12000))
        chunk = marked[offset: offset + max_chars]
        copy_list = "; ".join(f"{c['doc_id']} [{c['origin']}: {(c['folder'] or '').split(chr(92))[-1]}]"
                              for c in copies[:8])
        more = f" (+{len(copies) - 8} more)" if len(copies) > 8 else ""
        seg_summary = "; ".join(
            f"#{s.index} {s.kind} by {s.author or '?'} ({s.date or '?'})" for s in segs[1:]) or "none"
        head = (f"doc_id: {m['doc_id']}  (mailbox copies: {copy_list}{more})\n"
                f"Date: {m['date_local']}\nFrom: {_who(m)}\nTo: {(m['to_names'] or m['to_addrs'])[:400]}\n"
                f"Cc: {(m['cc_addrs'] or '')[:300]}\nSubject: {m['subject']}\n"
                f"Quoted/forwarded blocks: {seg_summary}\n"
                f"--- body chars {offset}-{offset + len(chunk)} of {len(marked)} ---\n")
        tail = "" if offset + max_chars >= len(marked) else \
            f"\n…[more: call read_email with offset={offset + max_chars}]"
        return head + chunk + tail

    def thread(self, doc_id: str | None = None, subject: str | None = None, limit: int = 30) -> str:
        from .parse import normalize_subject
        if doc_id:
            mid = self.store.mid_for(doc_id)
            if mid is None:
                return f"No email with doc_id {doc_id!r}."
            norm = self.store.message(mid)["subject_norm"]
        else:
            norm = normalize_subject(subject or "")
        if not norm:
            return "That email has no subject to thread on."
        limit = max(1, min(int(limit or 30), 60))
        with self.store.lock:
            rows = self.store.db.execute(
                "SELECT * FROM messages WHERE subject_norm=? ORDER BY date_utc", (norm,)).fetchall()
        out = [f"{len(rows)} distinct messages with subject ~ {norm!r}, chronological:"]
        for r in rows[:limit]:
            own = re.sub(r"\s+", " ", r["own_text"] or "")[:160]
            out.append(f"- {r['date_local']} | {r['doc_id']} | {_who(r)} | Subj: {r['subject'][:60]} | "
                       f"copies:{r['n_copies']}\n    own text: {own}")
        if len(rows) > limit:
            out.append(f"[{len(rows) - limit} more]")
        return _clip("\n".join(out))

    # --------------------------------------------------------------- variants
    def _vocab(self) -> dict[str, int]:
        """word -> number of distinct messages containing it (built once per case, on first use)."""
        if getattr(self.store, "_vocab", None) is None or self.store._vocab_n != self.store.ingested:
            counts: dict[str, int] = defaultdict(int)
            with self.store.lock:
                rows = self.store.db.execute("SELECT subject, body FROM messages").fetchall()
            for r in rows:
                for w in set(_WORD.findall(f"{r['subject']} {r['body']}".lower())):
                    counts[w] += 1
            self.store._vocab, self.store._vocab_n = dict(counts), self.store.ingested
        return self.store._vocab

    def spelling_variants(self, words: str, max_edits: int | None = None) -> str:
        vocab = self._vocab()
        out = []
        for word in _WORD.findall(words.lower())[:6]:
            k = max_edits if max_edits is not None else (1 if len(word) <= 5 else 2 if len(word) <= 9 else 3)
            k = max(0, min(int(k), 3))
            found = []
            for w, n in vocab.items():
                if abs(len(w) - len(word)) > k:
                    continue
                d = _edit_distance(word, w, k)
                if d <= k:
                    found.append((d, -n, w))
            # joined / split forms, e.g. "abx1" vs "abx 1"
            joined = [(0, -n, w) for w, n in vocab.items() if w != word and len(word) >= 4 and
                      w.replace("-", "") == word.replace("-", "")]
            found = sorted(set(found + joined))[:25]
            if found:
                out.append(f"{word!r}: " + ", ".join(f"{w} ({-n} msgs{'' if d == 0 else f', {d} edit' + ('s' if d > 1 else '')})"
                                                   for d, n, w in found))
            else:
                out.append(f"{word!r}: no word within {k} edits appears in this case")
        return "\n".join(out) + "\n(Search each variant you consider the same name, e.g. find_exact with regex=true.)"

    # --------------------------------------------------------------- sql
    def sql(self, query: str) -> str:
        q = query.strip().rstrip(";")
        if not re.match(r"^\s*(select|with)\b", q, re.I):
            return "Only SELECT queries are allowed."

        def authorizer(action, *args):
            allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
            return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

        with self.store.lock:
            db = self.store.db
            db.set_authorizer(authorizer)
            try:
                cur = db.execute(q)
                rows = cur.fetchmany(60)
                cols = [d[0] for d in cur.description or []]
            except sqlite3.Error as e:
                return f"SQL error: {e}"
            finally:
                db.set_authorizer(None)
        if not rows:
            return "0 rows."
        out = [" | ".join(cols)]
        for r in rows:
            out.append(" | ".join(re.sub(r"\s+", " ", str(v))[:300] for v in r))
        if len(rows) == 60:
            out.append("[stopped at 60 rows; add LIMIT/aggregate]")
        return _clip("\n".join(out))


TOOL_SPECS = [
    {
        "name": "search",
        "description": ("Ranked full-text search (BM25, stemmed) over subject+body of every distinct message in this "
                        "case. Use several phrasings. \"quoted phrase\" for adjacency, word* for prefixes, OR between "
                        "alternatives. Optional filters: after/before (YYYY-MM-DD, sender's local date, inclusive) and "
                        "sender (substring of address or name). Returns doc_id, date, sender, subject, snippet."),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "after": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                "before": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                "sender": {"type": "string"},
                "limit": {"type": "integer", "description": "1-25, default 10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_exact",
        "description": ("Every distinct message whose subject or body contains this exact text (case-insensitive, "
                        "line breaks ignored), oldest first, with each hit's location: in the text the envelope sender "
                        "wrote, or inside a quoted/forwarded block (with that block's own author and date). Use it to "
                        "verify quoted premises, find the earliest mention, and see who really wrote a passage. "
                        "Set regex=true for a Python regex."),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "regex": {"type": "boolean"},
                "after": {"type": "string"},
                "before": {"type": "string"},
                "field": {"type": "string", "enum": ["both", "subject", "body"]},
                "limit": {"type": "integer", "description": "rows to show, default 40"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "count_senders",
        "description": ("For an exact text (or regex), list every distinct envelope sender address of messages that "
                        "contain it, with display names, message counts, whether it appears in their own text or only "
                        "in quoted material, and first date. Use for any 'how many people/senders' question; merge "
                        "addresses that are the same person before comparing with a threshold."),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "regex": {"type": "boolean"},
                "after": {"type": "string"},
                "before": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "read_email",
        "description": ("Full email by doc_id: headers, all mailbox copies (with mailbox owner and folder, e.g. "
                        "'Sent Items' means the owner sent it), and the body with ⟦markers⟧ where each quoted or "
                        "forwarded block starts, naming that block's real author and date. Long bodies page with "
                        "offset."),
        "input_schema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string"},
                "offset": {"type": "integer"},
                "max_chars": {"type": "integer", "description": "default 6000, max 12000"},
            },
            "required": ["doc_id"],
        },
    },
    {
        "name": "thread",
        "description": ("All distinct messages sharing a normalised subject (RE:/FW: stripped), oldest first, with "
                        "the text each sender wrote. Give doc_id or subject."),
        "input_schema": {
            "type": "object",
            "properties": {"doc_id": {"type": "string"}, "subject": {"type": "string"},
                           "limit": {"type": "integer"}},
        },
    },
    {
        "name": "spelling_variants",
        "description": ("Words that actually occur in this case within a few letters of the given word(s) (variant "
                        "spellings, typos, joined/hyphenated forms), each with how many distinct messages contain it. "
                        "Run it on key names, projects and terms before counting, before calling something absent, and "
                        "before deciding which message mentioned something first."),
        "input_schema": {
            "type": "object",
            "properties": {"words": {"type": "string", "description": "one to six words"},
                           "max_edits": {"type": "integer", "description": "0-3; default scales with word length"}},
            "required": ["words"],
        },
    },
    {
        "name": "sql",
        "description": ("Read-only SQLite SELECT for counting/aggregation. Tables: messages(mid, doc_id, date_local "
                        "e.g. 'Wed 2001-01-31 08:12 PST', date_utc ISO, from_addr, from_name, to_addrs, cc_addrs, "
                        "to_names, subject, subject_norm, body, own_text = text the sender wrote before any quoted "
                        "block, n_copies) - one row per distinct message; copies(doc_id, mid, folder, origin) - one "
                        "row per mailbox copy. Use LIKE '%..%' (case-insensitive for ASCII). Max 60 rows shown."),
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
]

SUBMIT_SPEC = {
    "name": "submit_conclusion",
    "description": "File your final answer. Call exactly once, after investigating. This ends the investigation.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "last_documented_state": {
                "type": "string",
                "description": ("Internal, not shown to the court. The latest dated email that bears on the outcome "
                                "asked about: its date, doc_id and what it records (done, failed, postponed, still "
                                "pending, scheduled, requested). 'n/a' if the question is not about an outcome."),
            },
            "evidence_kind": {
                "type": "string",
                "enum": ["documented_happened", "documented_not_happened", "trail_stops", "not_an_outcome_question"],
                "description": ("Internal. documented_happened: an email records the event or state. "
                                "documented_not_happened: an email records a failure, refusal, cancellation, a "
                                "postponement past the date asked about, completion only on a later date, the item "
                                "still pending at or after the time asked about (for 'by the end of the record' or "
                                "'within this record', that means at or near the record's last date, not weeks "
                                "before it), or a final list or announcement without it. trail_stops: the latest email shows the matter scheduled, requested, "
                                "expected or in progress and no later email records the result; silence after a "
                                "scheduled date is trail_stops, not documented_not_happened. "
                                "not_an_outcome_question: authorship, counts, earliest mention, attribution."),
            },
            "conclusion": {"type": "string", "enum": ["yes", "no", "insufficient_evidence"]},
            "tempting_evidence": {"type": "string",
                                  "description": ("2-4 full sentences: the strongest evidence for the wrong reading, "
                                                  "naming doc_ids and what they say. Read on its own by the court: "
                                                  "never 'see above', 'x', 'n/a' or a placeholder.")},
            "decisive_rebuttal": {"type": "string",
                                  "description": ("2-5 full sentences: the evidence that settles the question (or shows "
                                                  "the record cannot), naming doc_ids, authors, dates and what they "
                                                  "say. Read on its own: never 'see above', 'x', 'n/a' or a "
                                                  "placeholder.")},
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "doc_id": {"type": "string"},
                        "excerpt": {"type": "string",
                                    "description": "Exact words copied from that email (one sentence or phrase)."},
                    },
                    "required": ["doc_id", "excerpt"],
                },
            },
            "timeline": {"type": "string",
                         "description": "Minimal dated timeline, oldest first, one line per event, with doc_ids."},
            "confidence": {"type": "number", "description": "0.0-1.0"},
        },
        "required": ["last_documented_state", "evidence_kind", "conclusion", "tempting_evidence",
                     "decisive_rebuttal", "citations", "timeline", "confidence"],
    },
}
