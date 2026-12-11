"""HTTP service in the take-home contract: /health, /reset, /ingest, /query."""
from __future__ import annotations

import logging
import os
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .agent import MODEL, Investigator, dump_trace
from .store import CaseStore

log = logging.getLogger("investigator")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

app = FastAPI(title="Enron email investigator")
STORE = CaseStore()
SESSIONS: dict[str, list[dict]] = {}
SESSIONS_LOCK = threading.Lock()
TRACE_DIR = os.environ.get("TRACE_DIR", "")
CASE_COUNTER = {"n": 0}


def _fallback(reason: str) -> dict:
    return {
        "conclusion": "insufficient_evidence",
        "tempting_evidence": "",
        "decisive_rebuttal": f"No conclusion could be reached: {reason}",
        "citations": [],
        "timeline": "",
        "confidence": 0.0,
    }


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/reset")
def reset() -> dict:
    STORE.reset()
    with SESSIONS_LOCK:
        SESSIONS.clear()
    CASE_COUNTER["n"] += 1
    log.info("reset: store cleared")
    return {"status": "ok"}


@app.post("/ingest")
async def ingest(request: Request) -> dict:
    payload = await request.json()
    emails = payload.get("emails") or []
    n = STORE.ingest(emails)
    return {"status": "ok", "ingested": n}


@app.post("/query")
def query(payload: dict) -> JSONResponse:
    question = str(payload.get("question", "")).strip()
    session_id = str(payload.get("session_id", "default"))
    turn = payload.get("turn", 0)
    if not question:
        return JSONResponse(_fallback("empty question"))
    with SESSIONS_LOCK:
        history = list(SESSIONS.get(session_id, []))
    t0 = time.time()
    try:
        result = Investigator(STORE).investigate_vote(question, history)
        answer = result.answer
        log.info("query session=%s turn=%s -> %s (%.0fs, $%.3f, %d steps) %s", session_id, turn,
                 answer["conclusion"], result.seconds, result.cost_usd, result.steps, "; ".join(result.notes))
    except Exception as e:  # noqa: BLE001 - the contract needs a valid answer, never a 500
        log.exception("query failed")
        answer = _fallback(f"{type(e).__name__} after {time.time() - t0:.0f}s")
    else:
        if TRACE_DIR:  # a trace that cannot be written must never cost the answer
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in session_id)
            try:
                dump_trace(os.path.join(TRACE_DIR, f"case{CASE_COUNTER['n']}", f"{safe}_turn{turn}.json"),
                           question, result)
            except OSError:
                log.exception("trace not written")
    with SESSIONS_LOCK:
        SESSIONS.setdefault(session_id, []).append({
            "turn": turn, "question": question, "conclusion": answer["conclusion"],
            "decisive_rebuttal": answer["decisive_rebuttal"], "citations": answer["citations"]})
    return JSONResponse(answer)


@app.get("/")
def root() -> dict:
    return {"service": "enron-investigator", "model": MODEL, "emails": STORE.ingested}
