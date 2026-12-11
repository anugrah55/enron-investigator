# Architecture

**Shape.** A FastAPI service (`server.py`) holds one case in an in-memory SQLite database. `/ingest` parses
raw emails, `/query` runs Claude tool loops over the database, and `/reset` drops it. Only emails ingested
since the last `/reset` are consulted.

**Ingest (`parse.py`, `store.py`).** Dates keep the sender's local clock next to a UTC sort key. Mailbox
copies of one message merge into one row, keeping every doc_id and folder. Each body is split into the
sender's own text and each quoted block (Outlook "Original Message", Lotus "Forwarded by", "Name on date"),
with its own author and date, because many questions turn on who wrote a passage versus who forwarded it.
SQLite FTS5 indexes the text. A 20,000-email case ingests in about 10 seconds.

**Tools (`tools.py`).** `search` (BM25, date and sender filters), `find_exact` (every hit, oldest first,
marked as own text or quoted block), `count_senders` (distinct people for thresholds), `read_email` (body
with quoted-block markers), `thread`, `spelling_variants` and read-only `sql`.

**Reasoning (`agent.py`, `prompts.py`).** `claude-haiku-5-5`, adaptive thinking, medium effort, prompt
caching. The system prompt holds the published keying standard and general traps: forwarder vs author,
draft vs outcome, retries, the coverage end, strict counts, earliest mention, spelling variants. The model
files its answer with a strict `submit_conclusion` tool. Two internal fields (the latest dated email on the
outcome and the kind of evidence it is) are checked against the conclusion, so silence after a scheduled
date cannot become "no". A placeholder field or an answer without citations is bounced once. Each question
runs three independent investigations in parallel, and the majority conclusion wins. A cap of 18 steps,
$0.15 and 7 minutes per investigation forces a submission. Follow-up turns in a session see earlier answers
and citations, and are told pressure is not evidence.

**Hygiene (`citations.py`).** Every citation is matched to its email and replaced by the exact original
span, or repaired to the right doc_id, or dropped. `/query` always returns valid JSON, never a 500.

**No question-specific knowledge.** No storyline fact or answer is in code or prompts. Tuning used a
separate labelled dev set (`dev/dev_questions.csv`) on storylines the test does not touch. `CHANGELOG.md`
gives each change's general reason.
