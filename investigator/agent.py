"""The investigation loop: Claude + the case tools, one question at a time."""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import anthropic

from .citations import verify_citations
from .prompts import FORCE_SUBMIT, SYSTEM_PROMPT, first_message
from .store import CaseStore
from .tools import SUBMIT_SPEC, TOOL_SPECS, Toolbox

MODEL = os.environ.get("INVESTIGATOR_MODEL", "claude-haiku-5-5")
EFFORT = os.environ.get("INVESTIGATOR_EFFORT", "medium")
MAX_STEPS = int(os.environ.get("INVESTIGATOR_MAX_STEPS", "18"))
BUDGET_USD = float(os.environ.get("INVESTIGATOR_BUDGET_USD", "0.15"))
TIME_LIMIT_S = float(os.environ.get("INVESTIGATOR_TIME_LIMIT_S", "420"))
VOTES = int(os.environ.get("INVESTIGATOR_VOTES", "3"))
VOTES_MAX = int(os.environ.get("INVESTIGATOR_VOTES_MAX", "7"))
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# $ per million tokens: input, output, cache read, cache write (5-minute TTL).
# Haiku 5.5 is billed at $0.50 / $2.50 above 100K prompt tokens; our prompts stay well below that.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
}


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    calls: int = 0

    def add(self, u) -> None:
        self.input += getattr(u, "input_tokens", 0) or 0
        self.output += getattr(u, "output_tokens", 0) or 0
        self.cache_read += getattr(u, "cache_read_input_tokens", 0) or 0
        self.cache_write += getattr(u, "cache_creation_input_tokens", 0) or 0
        self.calls += 1

    def cost(self, model: str) -> float:
        pi, po, pr, pw = PRICES.get(model, PRICES["claude-opus-5-5"])
        return (self.input * pi + self.output * po + self.cache_read * pr + self.cache_write * pw) / 1e6


@dataclass
class Result:
    answer: dict
    usage: Usage
    cost_usd: float
    steps: int
    seconds: float
    trace: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def _block_to_dict(b) -> dict:
    d = b.model_dump(exclude_none=True) if hasattr(b, "model_dump") else dict(b)
    return d


_JUNK = re.compile(r"^\W*(x|n/?a|none|tbd|placeholder|see above\b.*|as above\b.*|same as above\b.*)\W*$", re.I | re.S)


def answer_problems(answer: dict) -> list[str]:
    """What makes a filed answer unusable on its own (empty, placeholder or 'see above' fields)."""
    problems = []
    for key, minimum in (("tempting_evidence", 60), ("decisive_rebuttal", 80), ("timeline", 30)):
        value = str(answer.get(key, "")).strip()
        if len(value) < minimum or _JUNK.match(value) or re.search(r"\bsee above\b|\bplaceholder\b", value, re.I):
            problems.append(f"{key} must be full, standalone sentences with doc_ids (got {value[:40]!r})")
    if not answer.get("citations"):
        problems.append("citations must hold 2-5 exact quotes from the emails you rely on")
    kind, conclusion = answer.get("evidence_kind"), answer.get("conclusion")
    if kind in _FITS and conclusion not in _FITS[kind]:
        problems.append(f"conclusion '{conclusion}' does not fit evidence_kind '{kind}' ({_WHY[kind]}). Re-read the "
                        "latest email on the outcome, then correct whichever of the two the emails do not support")
    return problems


_FITS = {"documented_happened": {"yes"}, "documented_not_happened": {"no"}, "trail_stops": {"insufficient_evidence"},
         "not_an_outcome_question": {"yes", "no", "insufficient_evidence"}}
_WHY = {"documented_happened": "an email recording the event supports yes",
        "documented_not_happened": "an email recording the failure, postponement or pending state supports no",
        "trail_stops": "when no email records the result, the answer is insufficient_evidence; silence is not a "
                       "documented failure"}


class Investigator:
    def __init__(self, store: CaseStore, client: anthropic.Anthropic | None = None, model: str = MODEL,
                 effort: str = EFFORT, max_steps: int = MAX_STEPS, budget_usd: float = BUDGET_USD,
                 time_limit_s: float = TIME_LIMIT_S) -> None:
        self.store = store
        self.tools = Toolbox(store)
        self.client = client or anthropic.Anthropic(max_retries=4)
        self.model = model
        self.effort = effort
        self.max_steps = max_steps
        self.budget_usd = budget_usd
        self.time_limit_s = time_limit_s

    # ------------------------------------------------------------------ API call
    def _call(self, messages: list) -> anthropic.types.beta.BetaMessage:
        kwargs = dict(
            model=self.model,
            max_tokens=32000,
            system=[{"type": "text", "text": SYSTEM_PROMPT}],
            tools=[*TOOL_SPECS, SUBMIT_SPEC],
            messages=messages,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.model.startswith(("claude-opus", "claude-sonnet", "claude-fable")):
            # server-side refusal fallback exists for these models only (not for Haiku 5.5)
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
            with self.client.beta.messages.stream(**kwargs) as stream:
                return stream.get_final_message()
        with self.client.messages.stream(**kwargs) as stream:
            return stream.get_final_message()

    def _run_tool(self, name: str, args: dict) -> str:
        fn = {
            "search": self.tools.search,
            "find_exact": self.tools.find_exact,
            "count_senders": self.tools.count_senders,
            "read_email": self.tools.read_email,
            "thread": self.tools.thread,
            "sql": self.tools.sql,
            "spelling_variants": self.tools.spelling_variants,
        }.get(name)
        if fn is None:
            return f"Unknown tool {name}."
        try:
            return fn(**args)
        except TypeError as e:
            return f"Bad arguments for {name}: {e}"
        except Exception as e:  # noqa: BLE001 - a tool bug must not kill the investigation
            return f"Tool error in {name}: {type(e).__name__}: {e}"

    # ------------------------------------------------------------------ loop
    def investigate(self, question: str, history: list[dict] | None = None) -> Result:
        t0 = time.time()
        usage = Usage()
        notes: list[str] = []
        messages: list = [{"role": "user", "content": first_message(question, self.store.bounds(), history or [])}]
        trace: list = [{"role": "user", "content": messages[0]["content"]}]
        answer = None
        forced = False
        bounced = False
        steps = 0

        for steps in range(1, self.max_steps + 4):
            try:
                resp = self._call(messages)
            except anthropic.APIError as e:
                notes.append(f"API error at step {steps}: {type(e).__name__}: {e}")
                break
            usage.add(resp.usage)
            content = [_block_to_dict(b) for b in resp.content]
            messages.append({"role": "assistant", "content": resp.content})
            trace.append({"role": "assistant", "stop_reason": resp.stop_reason, "model": resp.model,
                          "content": [c for c in content if c.get("type") != "thinking" or c.get("thinking")]})
            if resp.stop_reason == "refusal":
                notes.append(f"refusal at step {steps}")
                break

            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            submit = next((b for b in tool_uses if b.name == "submit_conclusion"), None)
            if submit is not None:
                answer = dict(submit.input)
                problems = answer_problems(answer)
                if problems and not bounced:
                    # one chance to rewrite an incomplete product; the conclusion itself is kept if it isn't
                    bounced = True
                    notes.append("submission bounced: " + "; ".join(problems))
                    results = [{"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                "content": ("Not filed. Fix and call submit_conclusion again: " + "; ".join(problems)
                                            + ". Every field is read on its own by the court.")}
                               if b.id == submit.id else
                               {"type": "tool_result", "tool_use_id": b.id, "content": "Not run."}
                               for b in tool_uses]
                    messages.append({"role": "user", "content": results})
                    continue
                break

            spent = usage.cost(self.model)
            over = steps >= self.max_steps or spent >= self.budget_usd or (time.time() - t0) >= self.time_limit_s
            results = []
            for b in tool_uses:
                out = self._run_tool(b.name, dict(b.input)) if not forced else \
                    "Not run: investigation budget used. Call submit_conclusion now."
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
                trace.append({"role": "tool", "name": b.name, "input": b.input, "output": out})
            if over and not forced:
                forced = True
                notes.append(f"forced submit after {steps} steps, ${spent:.3f}, {time.time() - t0:.0f}s")
                results.append({"type": "text", "text": FORCE_SUBMIT})
            if not tool_uses:
                results = [{"type": "text", "text": "Call submit_conclusion now with your conclusion."}]
            messages.append({"role": "user", "content": results})

        if answer is None:
            notes.append("no submission; defaulting to insufficient_evidence")
            answer = {
                "conclusion": "insufficient_evidence",
                "tempting_evidence": "",
                "decisive_rebuttal": "The investigation ended before a conclusion was filed.",
                "citations": [],
                "timeline": "",
                "confidence": 0.1,
            }
        answer = self._finalize(answer, notes)
        return Result(answer=answer, usage=usage, cost_usd=round(usage.cost(self.model), 4), steps=steps,
                      seconds=round(time.time() - t0, 1), trace=trace, notes=notes)

    def investigate_vote(self, question: str, history: list[dict] | None = None, votes: int = VOTES,
                         max_votes: int = VOTES_MAX) -> Result:
        """Run `votes` independent investigations in parallel and return the majority conclusion.

        Single runs flip on borderline no / insufficient_evidence calls; a majority is steadier. If the
        first `votes` runs disagree, more runs are added up to `max_votes`, so only contested questions
        pay for the extra investigations. The returned product comes from the most complete and confident
        run among those in the majority.
        """
        if votes <= 1:
            return self.investigate(question, history)
        t0 = time.time()

        def batch(n: int) -> list[Result]:
            with ThreadPoolExecutor(max_workers=n) as pool:
                return list(pool.map(lambda _: self.investigate(question, history), range(n)))

        runs = batch(votes)
        if len({r.answer["conclusion"] for r in runs}) > 1 and max_votes > votes:
            runs += batch(max_votes - votes)
        tally = Counter(r.answer["conclusion"] for r in runs)
        best = max(tally.values())
        tied = [c for c, n in tally.items() if n == best]
        winner = max(tied, key=lambda c: sum(r.answer["confidence"] for r in runs if r.answer["conclusion"] == c))
        backing = [r for r in runs if r.answer["conclusion"] == winner]
        rep = max(backing, key=lambda r: (not answer_problems(r.answer), len(r.answer["citations"]) > 0,
                                          r.answer["confidence"]))
        answer = dict(rep.answer)
        mean_conf = sum(r.answer["confidence"] for r in backing) / len(backing)
        answer["confidence"] = round(mean_conf * len(backing) / len(runs), 2)
        usage = Usage()
        for r in runs:
            for k in ("input", "output", "cache_read", "cache_write", "calls"):
                setattr(usage, k, getattr(usage, k) + getattr(r.usage, k))
        notes = [f"votes: " + ", ".join(f"{c} x{n}" for c, n in tally.most_common())]
        for i, r in enumerate(runs):
            notes += [f"run{i + 1}: {n}" for n in r.notes]
        return Result(answer=answer, usage=usage, cost_usd=round(sum(r.cost_usd for r in runs), 4),
                      steps=sum(r.steps for r in runs), seconds=round(time.time() - t0, 1),
                      trace=[{"run": i + 1, "conclusion": r.answer["conclusion"], "trace": r.trace}
                             for i, r in enumerate(runs)], notes=notes)

    def _finalize(self, answer: dict, notes: list[str]) -> dict:
        conclusion = str(answer.get("conclusion", "")).strip().lower().replace(" ", "_")
        if conclusion not in ("yes", "no", "insufficient_evidence"):
            notes.append(f"invalid conclusion {conclusion!r} -> insufficient_evidence")
            conclusion = "insufficient_evidence"
        cites, report = verify_citations(self.store, answer.get("citations") or [])
        notes.extend(report)
        try:
            conf = float(answer.get("confidence", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        return {
            "conclusion": conclusion,
            "tempting_evidence": str(answer.get("tempting_evidence", "")),
            "decisive_rebuttal": str(answer.get("decisive_rebuttal", "")),
            "citations": cites,
            "timeline": str(answer.get("timeline", "")),
            "confidence": max(0.0, min(1.0, conf)),
        }


def dump_trace(path: str, question: str, result: Result) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"question": question, "answer": result.answer, "cost_usd": result.cost_usd,
                   "steps": result.steps, "seconds": result.seconds, "notes": result.notes,
                   "usage": result.usage.__dict__, "trace": result.trace}, f, indent=1, default=str)
