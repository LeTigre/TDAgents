"""Router: picks a model for every role from what the task looks like.

A cheap model (Haiku) classifies the task: kind and difficulty. The mapping from the class to models is a
plain table (ROUTES), so the decision is visible, testable and easy to tune from eval results. Without an
LLM (fake backend, CI) a keyword classifier does the same job. On a retry the coder moves one tier up
(escalate): a task that Haiku failed once gets Sonnet, then Opus.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
TIERS = [HAIKU, SONNET, OPUS]

# difficulty -> models per role. Planner and QA decide what "done" means, so they get the stronger model
# earlier than the coder; data edits are cheap and well covered by tools.
ROUTES = {
    "easy":   {"planner": HAIKU,  "artist": HAIKU,  "coder": HAIKU,  "balancer": HAIKU,  "level_designer": HAIKU,  "qa": HAIKU},
    "medium": {"planner": SONNET, "artist": HAIKU,  "coder": HAIKU,  "balancer": HAIKU,  "level_designer": HAIKU,  "qa": SONNET},
    "hard":   {"planner": SONNET, "artist": SONNET, "coder": SONNET, "balancer": SONNET, "level_designer": SONNET, "qa": SONNET},
}

CLASSIFY_PROMPT = """You route tasks for a team of agents that changes a Unity Tower Defence game.
Classify the task. kind: data (numbers in scene/prefab data), content (new tower/enemy/wave from existing parts),
code (new C# logic), bugfix (find and fix a bug), art (new images/look), balance (tune numbers until a
measured play result is reached: too easy/hard, win rate, lives left), level (change the map layout: the
road the enemies walk, where towers can be built, a new level or map), judgement (the request is unclear or
contradicts itself). difficulty: easy (one or two values), medium (several related changes or one small code
change), hard (new mechanic across C# + data + UI, a bug without a hint where it is, or anything risky).
Do not read files, answer from the task text."""

KINDS = ["data", "content", "code", "bugfix", "art", "balance", "level", "judgement"]
DIFFICULTIES = ["easy", "medium", "hard"]

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["kind", "difficulty", "reason"],
          "properties": {"kind": {"type": "string", "enum": KINDS},
                         "difficulty": {"type": "string", "enum": DIFFICULTIES},
                         "reason": {"type": "string"}}}


@dataclass
class Route:
    kind: str
    difficulty: str
    models: dict
    reason: str
    by: str = "keywords"                 # "llm", "local" (fine-tuned model) or "keywords"
    cost_usd: float = 0.0
    extra: dict = field(default_factory=dict)


def plan_models(difficulty: str, kind: str) -> dict:
    m = dict(ROUTES.get(difficulty, ROUTES["medium"]))
    if kind in ("code", "bugfix") and difficulty != "easy":
        m["coder"] = SONNET if m["coder"] == HAIKU else m["coder"]
    if kind == "judgement":
        m["planner"] = max(m["planner"], SONNET, key=TIERS.index)   # spotting a contradiction is the planner's job
    return m


def escalate(models: dict, role: str = "coder") -> dict:  # also used for the balancer
    """One tier up for a role after QA rejected the attempt (Haiku -> Sonnet -> Opus)."""
    m = dict(models)
    cur = m.get(role, HAIKU)
    i = TIERS.index(cur) if cur in TIERS else 0
    m[role] = TIERS[min(i + 1, len(TIERS) - 1)]
    return m


_CODE = re.compile(r"\b(C#|class|method|enum|field|logic|implement|mechanic|upgrade|click|UI|tag)\b", re.I)
_BUG = re.compile(r"\b(bug|crash|broken|never|wrong|fix)\b", re.I)
_ART = re.compile(r"\b(texture|look|art|icon|image|material|skin|model)\b", re.I)
_NEW = re.compile(r"\b(add|new|create)\b", re.I)


_LEVEL = re.compile(r"\b(level layout|map|enemy path|road|waypoints?|new level|build cells|chokepoint)\b", re.I)
_BALANCE = re.compile(r"\b(balance|retune|too easy|too hard|lives left|bot_skill|win rate)\b", re.I)


def classify_keywords(task: str) -> tuple[str, str, str]:
    words = len(task.split())
    if _LEVEL.search(task):
        return "level", "hard", "level layout words"
    if _BALANCE.search(task):
        return "balance", "hard" if words > 40 else "medium", "balance words"
    if re.search(r"\b(bug report|fix|fixed|broken)\b", task, re.I):
        return "bugfix", "hard" if words > 25 else "medium", "bug report"
    if _ART.search(task) and re.search(r"\b(generate|texture|art|look)\b", task, re.I):
        return "art", "medium", "art words"
    if _CODE.search(task):
        return "code", "hard" if words > 60 else "medium", "code words"
    if _NEW.search(task):
        return "content", "medium", "adds content"
    return "data", "easy" if words < 30 else "medium", "short data change"


async def route(task: str, tracer=None, use_llm: bool | None = None) -> Route:
    """use_llm=None: LLM unless TD_BACKEND=fake (tests, CI). TD_ROUTER=local: the fine-tuned local model
    (tdagents/finetune.py) instead of Haiku: no API call, no cost."""
    if use_llm is not False and os.environ.get("TD_ROUTER") == "local":
        import asyncio
        from .finetune import LocalRouter
        kind, diff, why = await asyncio.to_thread(lambda: LocalRouter.get().classify(task))
        rt = Route(kind, diff, plan_models(diff, kind), why, "local")
        _emit(tracer, rt)
        return rt
    if use_llm is None:
        use_llm = os.environ.get("TD_BACKEND", "unity") != "fake"
    if use_llm:
        from .agents import run_agent
        r = await run_agent("router", f"TASK:\n{task}", tracer, model=HAIKU, max_budget_usd=0.2)
        if r.ok and r.output:
            kind, diff = r.output["kind"], r.output["difficulty"]
            rt = Route(kind, diff, plan_models(diff, kind), r.output.get("reason", ""), "llm", r.cost_usd)
            _emit(tracer, rt)
            return rt
    kind, diff, why = classify_keywords(task)
    rt = Route(kind, diff, plan_models(diff, kind), why)
    _emit(tracer, rt)
    return rt


def _emit(tracer, rt: Route):
    if tracer is not None:
        tracer.emit("route", "router", task_kind=rt.kind, difficulty=rt.difficulty, models=rt.models,
                    reason=rt.reason, by=rt.by, cost_usd=rt.cost_usd)
