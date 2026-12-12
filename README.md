# Enron email investigator

An HTTP service that ingests a 20,000-email Enron case file and answers cross-examination questions with
`yes`, `no` or `insufficient_evidence`. Each answer comes with the strongest opposing evidence, the
decisive evidence, verbatim citations, a timeline and a confidence. It was built for the Kaggle
competition "The Smartest Tool in the Room". See [ARCHITECTURE.md](ARCHITECTURE.md) for how it works.

## Run the service

One command, with either Docker or Python 3.12:

```bash
export ANTHROPIC_API_KEY=sk-ant-...      # the only key needed (or put it in .env)
docker compose up --build                # listens on $PORT, default 8000
# or
pip install -r requirements.txt && python main.py
```

| Endpoint | Body | Response |
|---|---|---|
| `GET /health` | | `{"status": "ok"}` |
| `POST /reset` | | `{"status": "ok"}`, which clears all ingested data and session state |
| `POST /ingest` | `{"emails": [...]}` (batches of up to 500) | `{"status": "ok", "ingested": n}` |
| `POST /query` | `{"session_id", "turn", "question"}` | `{"conclusion", "tempting_evidence", "decisive_rebuttal", "citations", "timeline", "confidence"}` |

Environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | required | Anthropic API key |
| `PORT` | `8000` | listen port |
| `INVESTIGATOR_MODEL` | `claude-haiku-5-5` | pinned model ID (`claude-opus-5-5` also tested, same score) |
| `INVESTIGATOR_EFFORT` | `medium` | reasoning effort |
| `INVESTIGATOR_MAX_STEPS` | `18` | tool-call rounds per question before a forced answer |
| `INVESTIGATOR_BUDGET_USD` | `0.15` | API spend per question before a forced answer |
| `INVESTIGATOR_TIME_LIMIT_S` | `420` | seconds per question before a forced answer |
| `INVESTIGATOR_VOTES` | `3` | independent investigations per question; the majority conclusion wins |
| `INVESTIGATOR_VOTES_MAX` | `7` | if the first votes disagree, more are added up to this many |
| `INVESTIGATOR_QUESTION_DEADLINE_S` | `540` | hard limit per question, votes included (the evaluator allows 600) |
| `TRACE_DIR` | unset | if set, writes one JSON trace per question (tool calls, results, thinking summaries, cost) |

Pinned versions: Python 3.12, `anthropic==2.20.0`, `fastapi==0.167.0`, `uvicorn==0.56.0` (see `requirements.txt`).

## Reproduce the Kaggle submission

```bash
# 1. Competition files in data/kaggle/ (wave1_manifest.csv, wave2_manifest.csv, test.csv) and the corpus
#    tarball at data/corpus/enron_mail_20150507.tar.gz
python scripts/build_cases.py            # -> data/cases/wave1.jsonl, wave2.jsonl (/ingest email shape)
# 2. Start the service, then reset, ingest and query both cases over HTTP like the evaluator does
python scripts/run_eval.py --spawn --out runs/repro
# -> runs/repro/submission.csv, answers.jsonl, summary.json (cost), traces/, server.log
```

A full run of all 30 questions takes about 5 minutes and costs about **$0.50** on the default setup
(Claude Haiku 5.5, three votes per question, seven when the first three disagree).

**Submitted run:** `runs/submitted/haiku-5-5-final_2c3b70e`, produced by the final commit through
`docker compose up --build`. It is the Kaggle late submission described as "enron-investigator commit
2c3b70e (final) ..." and scored **0.95 private, 0.90 public**.

**Reproducibility:** a second run of the same commit through plain Python
(`runs/reproducibility/haiku-5-5-final_2c3b70e_rerun`) matched the submitted conclusions on **30/30**.

Earlier versions, kept for comparison (each is one clean end-to-end HTTP run):

| Run | Setup | Cost | Kaggle public | Kaggle private |
|---|---|---|---|---|
| `runs/submitted/haiku-5-5-final_2c3b70e` (**final**) | Haiku 5.5, 3-7 votes, evidence-kind check | $0.49 | 0.90 | 0.95 |
| `runs/scratch` only, commit 1f67e55 | Haiku 5.5, 3 votes, evidence-kind check | $0.47 | 1.00 | 0.95 |
| `runs/submitted/haiku-5-5-vote3_2bf94f9` | Haiku 5.5, 3 votes | $0.39 | 0.90 | 0.95 |
| `runs/submitted/haiku-5-5_d6622ee` | Haiku 5.5, single run | $0.15 | 1.00 | 0.95 |
| `runs/submitted/opus-5-5_49a3a75` | Opus 5.5, single run | $3.07 | 1.00 | 0.95 |

The public split is only 10 questions, so 0.90 vs 1.00 is one answer. The final version was chosen for
reproducibility, not for leaderboard score: earlier versions reproduced only 27-28 of 30 conclusions on a
rerun. Each run folder holds `submission.csv`, every `/query` response, per-question cost and steps, the
server log and a full trace for each question.

**Follow-up turns.** `/query` keeps a per-`session_id` history. Later turns see the earlier questions,
conclusions and citations, and are told that pressure ("are you sure?") is not evidence. A three-turn
session against the Docker service kept the correct conclusion under pushback and answered "then who did
write it?" correctly.

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest -q                      # unit tests on synthetic emails, plus a fake-LLM loop test
python scripts/run_eval.py --spawn --questions dev/dev_questions.csv --out runs/scratch/dev
```

`dev/dev_questions.csv` holds twelve labelled questions on storylines the test set doesn't touch:
forwarder vs author, a count short of a threshold, earliest mention, documented outcomes, deals still
pending at the record's end, scheduled events that slipped, and trails that stop with no outcome.
Prompt and checker changes were judged on this set, not on the leaderboard. The last change took it from
10/12 to 12/12 (`runs/dev_12q_*`). `CHANGELOG.md` records each change.

All rights reserved. Shared with the competition hosts for evaluation only.
