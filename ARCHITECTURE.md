# Architecture

**Shape.** A FastAPI service (`investigator/server.py`) holds one case at a time in an in-memory SQLite
database. `/ingest` parses each raw email, `/query` runs a Claude tool-use loop over that database, and
`/reset` drops it. Nothing outside the emails ingested since the last `/reset` is consulted.

**Ingest (`parse.py`, `store.py`).** Each `raw` file is parsed with the standard library. Dates keep the
sender's local clock ("Wed 2001-01-31 08:12 PST") next to a UTC sort key, because "morning notice" and
"first email to say X" questions depend on the local time. Mailbox copies of one message (the sender's
Sent folder plus every recipient's inbox) merge into one row by sender, timestamp, subject and a body
hash. All doc_ids and mailbox folders are kept, so a copy in someone's Sent folder shows who sent it.
Every body is split into the part the sender wrote and each quoted block (Outlook "Original Message",
Lotus Notes "Forwarded by" and "Name on date" headers), each with its own author and date. Many
questions turn on who wrote a passage versus who forwarded it. SQLite FTS5 (BM25, Porter stemming)
indexes subject and body. One 20,000-email case ingests in about 5 seconds.

**Tools (`tools.py`).**
- `search`: ranked search with date and sender filters.
- `find_exact`: every message containing a phrase, oldest first, saying whether the hit is in the
  sender's own text or inside a quoted block and whose block it is. Line breaks are ignored.
- `count_senders`: distinct sender addresses with display names, so the model can merge aliases before
  comparing against a threshold.
- `read_email`: headers, every mailbox copy, and the body with markers that name each quoted block's
  author.
- `thread`: messages grouped by normalised subject.
- `sql`: read-only SELECT for aggregation.

**Reasoning (`agent.py`, `prompts.py`).** The model is `claude-haiku-5-5` with adaptive thinking at medium
effort, in a manual tool loop with prompt caching. `claude-opus-5-5` scores the same on Kaggle at 20 times
the cost. The system prompt holds the published keying standard
(yes = documented, no = documented failure or absence within coverage, insufficient_evidence = the trail
stops) and a checklist of general traps: forwarder vs author, plan or draft vs executed outcome, retries
and sequences, the coverage end, distinct-person counts against strict thresholds, earliest mention
including forwarded copies, loaded premises, spelling variants, and "routed for review" vs "approved".
The model has to build the tempting case and then look for what defeats it. A per-question cap of
18 steps, $0.15 and 7 minutes ends with a forced `submit_conclusion`, whose strict schema is the
`/query` response.

**Answer hygiene (`citations.py`).** Every citation is located in its email, ignoring whitespace, and
replaced by the exact original span. If it isn't found there, the other emails are searched (which
fixes a wrong doc_id), then a fuzzy match on the longest run of words is tried. Anything still
unmatched is dropped and logged. `/query` always returns valid JSON: errors fall back to
`insufficient_evidence` with confidence 0, never a 500.

**No question-specific knowledge.** No storyline fact, name or answer appears in code or prompts. Tuning
used a separate labelled dev set (`dev/dev_questions.csv`) built on storylines the test questions don't
touch. `CHANGELOG.md` records each change and its general reason.
