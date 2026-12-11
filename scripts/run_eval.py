"""Run the 30 questions end to end over HTTP, the way the hosts' evaluator does.

For each case: POST /reset, POST /ingest in batches of 500 until all 20,000
emails are in, then POST /query once per question. Writes, under --out:
  answers.jsonl   full /query response per question
  submission.csv  question_id,answer (the conclusion field) in test.csv order
  summary.json    cost, time and steps per question (read from the server traces)
  traces/         one JSON per question: every tool call, tool result and thinking summary
  server.log      the service log (with --spawn)

    python scripts/run_eval.py --spawn --out runs/scratch/try1
    python scripts/run_eval.py --spawn --only Q02,Q17 --out runs/scratch/q2q17
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import glob
import json
import os
import socket
import pathlib
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parent.parent


def wait_health(url: str, timeout: float = 60) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if httpx.get(f"{url}/health", timeout=2).json().get("status") == "ok":
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"service at {url} did not come up")


def load_case(path: pathlib.Path) -> list[dict]:
    with open(path) as f:
        return [json.loads(line) for line in f]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--cases", default=str(ROOT / "data/cases"))
    ap.add_argument("--questions", default=str(ROOT / "data/kaggle/test.csv"))
    ap.add_argument("--only", default="", help="comma-separated question_ids")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--out", required=True)
    ap.add_argument("--spawn", action="store_true", help="start `python main.py` with TRACE_DIR=<out>/traces")
    args = ap.parse_args()

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(args.questions, newline="") as f:
        questions = list(csv.DictReader(f))
    only = {q.strip() for q in args.only.split(",") if q.strip()}
    todo = [q for q in questions if not only or q["question_id"] in only]

    server = None
    if args.spawn:
        port = int(args.url.rsplit(":", 1)[-1])
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                sys.exit(f"--spawn: port {port} is already in use (an old server or container?); stop it "
                         f"or pass --url http://127.0.0.1:<free port>")
        env = dict(os.environ, TRACE_DIR=str(out / "traces"), PORT=str(port))
        server = subprocess.Popen([sys.executable, str(ROOT / "main.py")], cwd=ROOT, env=env,
                                  stdout=open(out / "server.log", "a"), stderr=subprocess.STDOUT)
    try:
        wait_health(args.url)
        answers: dict[str, dict] = {}
        t_start = time.time()
        for wave in ("wave1", "wave2"):
            wave_qs = [q for q in todo if q["wave"] == wave]
            if not wave_qs:
                continue
            emails = load_case(pathlib.Path(args.cases) / f"{wave}.jsonl")
            httpx.post(f"{args.url}/reset", timeout=60).raise_for_status()
            t0 = time.time()
            total = 0
            for i in range(0, len(emails), 500):
                r = httpx.post(f"{args.url}/ingest", json={"emails": emails[i:i + 500]}, timeout=300)
                r.raise_for_status()
                total += r.json()["ingested"]
            print(f"{wave}: ingested {total:,} emails in {time.time() - t0:.0f}s", flush=True)

            def ask(q: dict) -> tuple[str, dict, float]:
                t = time.time()
                r = httpx.post(f"{args.url}/query", timeout=900, json={
                    "session_id": q["question_id"], "turn": 1, "question": q["question"]})
                r.raise_for_status()
                return q["question_id"], r.json(), time.time() - t

            with cf.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
                for qid, ans, secs in pool.map(ask, wave_qs):
                    answers[qid] = ans
                    print(f"  {qid}: {ans['conclusion']:<22} conf={ans['confidence']:.2f} "
                          f"cites={len(ans['citations'])} {secs:.0f}s", flush=True)
                    with open(out / "answers.jsonl", "a") as f:
                        f.write(json.dumps({"question_id": qid, "wave": wave, **ans}) + "\n")

        with open(out / "submission.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["question_id", "answer"])
            for q in questions:
                if q["question_id"] in answers:
                    w.writerow([q["question_id"], answers[q["question_id"]]["conclusion"]])

        expected = {q["question_id"]: q["expected"].strip().lower() for q in questions if q.get("expected")}
        score = None
        if expected:
            graded = [qid for qid in answers if qid in expected]
            right = [qid for qid in graded if answers[qid]["conclusion"] == expected[qid]]
            score = {"correct": len(right), "graded": len(graded),
                     "wrong": {qid: f"{answers[qid]['conclusion']} (expected {expected[qid]})"
                               for qid in graded if qid not in right}}
            print(f"dev score: {len(right)}/{len(graded)} wrong={score['wrong']}")

        per_q = {}
        for path in glob.glob(str(out / "traces/**/*.json"), recursive=True):
            with open(path) as f:
                t = json.load(f)
            qid = pathlib.Path(path).stem.split("_turn")[0]
            per_q[qid] = {"cost_usd": t["cost_usd"], "steps": t["steps"], "seconds": t["seconds"],
                          "notes": t["notes"], "conclusion": t["answer"]["conclusion"]}
        summary = {"questions": len(answers), "dev_score": score, "wall_seconds": round(time.time() - t_start),
                   "total_cost_usd": round(sum(v["cost_usd"] for v in per_q.values()), 3), "per_question": per_q}
        (out / "summary.json").write_text(json.dumps(summary, indent=1))
        print(f"done: {len(answers)} answers, ${summary['total_cost_usd']}, {summary['wall_seconds']}s -> {out}")
    finally:
        if server:
            server.terminate()
            server.wait(timeout=20)


if __name__ == "__main__":
    main()
