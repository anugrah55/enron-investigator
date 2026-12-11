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
| `INVESTIGATOR_MODEL` | `claude-opus-5-5` | pinned model ID |
| `INVESTIGATOR_EFFORT` | `medium` | reasoning effort |
| `INVESTIGATOR_MAX_STEPS` | `16` | tool-call rounds per question before a forced answer |
| `INVESTIGATOR_BUDGET_USD` | `0.60` | API spend per question before a forced answer |
| `INVESTIGATOR_TIME_LIMIT_S` | `420` | seconds per question before a forced answer |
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

The run makes about 30 investigations at roughly $0.4–0.6 each, so expect under $20 in total. Model
output varies a little from run to run (Rule 4 asks for 27 of 30 matching conclusions).

The submitted run is in `runs/submitted/`: `submission.csv`, every `/query` response, per-question cost
and steps, the server log and a full trace for each question.

- Kaggle submission: _filled in after submitting_
- Public / private score: _filled in after submitting_

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest -q                      # unit tests on synthetic emails, plus a fake-LLM loop test
python scripts/run_eval.py --spawn --questions dev/dev_questions.csv --out runs/scratch/dev
```

`dev/dev_questions.csv` holds seven labelled questions on storylines the test set doesn't touch, one per
trap type: forwarder vs author, a count short of a threshold, earliest mention, an unresolved plan, a
documented outcome inside a forwarded block, and a deal still pending at the end of the record. Prompt
changes were judged on this set, not on the leaderboard. `CHANGELOG.md` records each change.

All rights reserved. Shared with the competition hosts for evaluation only.
