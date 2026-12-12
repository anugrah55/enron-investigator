# Changelog

Each change and the general reason for it. No change encodes a fact or answer about a test question.

## 2026-12-11
- Initial service: parser, case store with copy merging, six investigation tools, Claude tool loop,
  citation checker, HTTP contract, evaluation client.
- Segmenter skipped lines longer than 400 characters: a few bodies with ~5,000-character lines made the
  header regexes backtrack (one case took 268 s to ingest; now about 5 s).
- Header scanner reads wrapped To/Cc lists and blank lines inside Lotus Notes header blocks (subjects
  of quoted blocks were often missed).
- Wrapped "Forwarded by ... on <date>" rules are recognised.
- Prompt: search spelling variants before calling something absent or earliest, or counting it. Found
  while building the dev set: one project appears under two spellings.
- Dev set of 7 labelled questions on storylines outside the test set.
- New tool `spelling_variants`: the dev trace for the count question showed the model's regex caught two
  spellings of a name and missed a third. The tool lists words in the case within a few edits of a name,
  with message counts. Dev set: 7/7 at medium effort, about $0.08 a question.

## 2026-12-12
- Opus 5.5 baseline (commit 49a3a75, effort medium): one clean run of all 30, $3.07, 170 s.
  Kaggle late submission: public 1.00, private 0.95.
- Default model switched to `claude-haiku-5-5` to keep spend minimal (owner's call). Server-side
  refusal fallback is used only on models that support it. Per-question cap $0.15, 18 steps.
  Dev set: 6/7 at medium ($0.03 for all 7) and 6/7 at high ($0.06); the miss in both is the
  no-vs-insufficient_evidence item, D04.
- Reproducibility check: a second Haiku run matched the submitted Haiku answers on 27/30, the bare
  minimum. All three flips were no vs insufficient_evidence. Added a majority vote of three parallel
  investigations per question (`INVESTIGATOR_VOTES=3`). The returned product comes from the most
  confident run in the majority, and confidence is scaled by the share of runs that agree.
- Voting run (commit 2bf94f9): $0.39, Kaggle public 0.90, private 0.95. A rerun of the same commit
  matched on 28/30, with both differences being no vs insufficient_evidence. This is the repository's
  default and its named submission. The configuration was not chosen by leaderboard score: the
  single-run Haiku submission scored 1.00 public, but voting is kept for reproducibility.
- Docker check: `docker compose up --build` reads the key from an optional `.env` and passes
  `INVESTIGATOR_VOTES` through. A dev question answered over HTTP against the container was correct.
- Follow-up turns: a three-turn session ("then who did write it?", "are you sure?") got the right
  conclusions, but later answers said "See above". Earlier turns now carry their citations into the
  context, and the prompt requires standalone fields and says pressure is not evidence.
- Answer quality: the saved Haiku runs had 4-12 answers per run with junk fields ("x", "n/a", "See
  above", "placeholder"); Opus had none. Field descriptions now ask for full standalone sentences. A
  filed answer with junk fields or no citations is bounced once with the problems named, and voting
  prefers a complete answer among the majority.
- no vs insufficient_evidence (all three reproducibility flips were this call). Added five dev
  questions on storylines outside the test set (D08-D12): scheduled events that slipped (no), a
  trail that stops after a postponement (insufficient_evidence), an approval with no decision
  recorded (insufficient_evidence), and a completed closing (yes). Baseline 10/12: both misses
  answered no on silence after a scheduled date. Change: `submit_conclusion` now asks for two
  internal fields (the latest dated email on the outcome, and the kind of evidence it is). They are
  stripped from the `/query` response. A conclusion that does not fit its evidence kind is bounced
  once, and the prompt's coverage rule says silence is not a documented failure. "Still pending"
  must be at or near the record's end, as in the published example. Dev: 11/12, then 12/12. The
  three pending-at-the-end "no" cases stayed unanimous.
- Final-pipeline reproducibility was 27/30 (Docker run vs a Python rerun of commit 1f67e55), the bare
  minimum. Every flip was a question whose three votes split 2-1. Split votes now add four more
  investigations (majority of seven, `INVESTIGATOR_VOTES_MAX=7`). Unanimous questions still stop at
  three, so this costs about $0.10 per full run.
- Robustness: a reproducibility run hung for 19 minutes on API streams that stopped sending data. The
  client now has a 120 s read timeout, so a stalled stream is retried. A vote that raises, files
  nothing, or outlives the question is dropped from the tally instead of counting as
  insufficient_evidence. Every question finishes within a 540 s deadline (the evaluator allows
  600 s), escalation included.
- Final run (commit 2c3b70e, through `docker compose up --build`): $0.49, Kaggle private 0.95, public
  0.90. A plain-Python rerun of the same commit matched it 30/30. Named as the submission because the
  repository reproduces it. Commit 1f67e55 scored 1.00 public, but the final code matches that run
  on only 27/30.
