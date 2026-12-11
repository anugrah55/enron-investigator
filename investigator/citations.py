"""Make every citation a verbatim quote from the email it names.

The model sometimes trims punctuation, joins wrapped lines, or names the wrong
copy of an email. A citation must quote its email exactly, so each excerpt is
located in the cited email (whitespace-insensitive) and replaced by the exact
original span. If it is not there, the excerpt is looked for in other emails
of the case (fixing the doc_id), then fuzzily (longest run of matching words).
Anything still unmatched is dropped and logged.
"""
from __future__ import annotations

import difflib
import re

from .store import CaseStore

MIN_FUZZY_WORDS = 6


def _pattern(excerpt: str) -> re.Pattern | None:
    words = re.findall(r"\S+", excerpt.strip().strip('"“”').strip())
    if not words:
        return None
    return re.compile(r"\s+".join(re.escape(w) for w in words))


def _texts(store: CaseStore, doc_id: str) -> list[str]:
    rec = store.records.get(doc_id)
    if rec is None:
        return []
    return [rec.body or "", rec.subject or "", rec.raw or ""]


def _find(store: CaseStore, doc_id: str, pat: re.Pattern) -> str | None:
    for text in _texts(store, doc_id):
        m = pat.search(text)
        if m:
            return text[m.start():m.end()]
    return None


def _fuzzy(store: CaseStore, doc_id: str, excerpt: str) -> str | None:
    rec = store.records.get(doc_id)
    if rec is None:
        return None
    body = rec.body or ""
    tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"\S+", body)]
    want = re.findall(r"\S+", excerpt)
    if not tokens or len(want) < MIN_FUZZY_WORDS:
        return None
    sm = difflib.SequenceMatcher(None, [t[2].lower() for t in tokens], [w.lower() for w in want], autojunk=False)
    i, _, size = max(sm.get_matching_blocks(), key=lambda b: b.size)
    if size < MIN_FUZZY_WORDS:
        return None
    return body[tokens[i][0]: tokens[i + size - 1][1]]


def verify_citations(store: CaseStore, citations: list[dict]) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    notes: list[str] = []
    seen = set()
    for c in citations:
        doc_id = str(c.get("doc_id", "")).strip()
        excerpt = str(c.get("excerpt", ""))
        pat = _pattern(excerpt)
        if pat is None:
            notes.append(f"citation dropped (empty excerpt) {doc_id}")
            continue
        exact = _find(store, doc_id, pat)
        if exact is None:
            # same words in a different email of this case?
            for other_id in store.records:
                if other_id != doc_id and (hit := _find(store, other_id, pat)):
                    notes.append(f"citation doc_id fixed {doc_id} -> {other_id}")
                    doc_id, exact = other_id, hit
                    break
        if exact is None:
            exact = _fuzzy(store, doc_id, excerpt)
            if exact:
                notes.append(f"citation trimmed to matching words in {doc_id}")
        if exact is None:
            notes.append(f"citation dropped (not found verbatim) {doc_id}: {excerpt[:80]!r}")
            continue
        key = (doc_id, exact)
        if key in seen:
            continue
        seen.add(key)
        out.append({"doc_id": doc_id, "excerpt": exact})
    return out, notes
