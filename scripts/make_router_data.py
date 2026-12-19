"""Training data for the fine-tuned router (tdagents/finetune.py).

1. Sonnet writes task requests for every (kind, difficulty) cell of the router, in many voices
   (producer, player bug report, designer, short chat message, non-native English).
   The train and test sets are written in separate calls with different voices, so the test
   is not made of near-copies of training examples.
2. Opus labels every request on its own with the router prompt (it does not see the cell the
   request was written for). Its label is the training target: the small model learns to copy
   a strong teacher (distillation). How often the teacher agrees with the cell is printed.

  .venv/bin/python scripts/make_router_data.py            # -> data/router/{raw,train,valid,test_tasks}.jsonl
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tdagents import config  # noqa: E402
from tdagents.router import CLASSIFY_PROMPT, DIFFICULTIES, KINDS  # noqa: E402

OUT = ROOT / "data" / "router"
GAME = """The game: a 3D Tower Defence in Unity (C#). Towers: Base, Fire, Ice (LV1 and LV2 of each), bought with gold
in a build menu (TowerPlacer: tower list with name, prefab, cost; start gold 300; a 12x8 build grid; selling refunds
half). Enemies: Private, Sergeant, Tank (prefabs with speed, max health, reward). WaveSpawner: 8 waves, each a list
of groups (enemy prefab, count, interval, delay, health multiplier); 20 lives. Enemies walk a road along path points
(EnemyPath) from the spawn to the base; no-build zones cover the road. Towers: damage, fire rate, range, target mode,
projectiles, Fire splash, Ice slow. UI is OnGUI (HUD, tower cards, sell tag). A bot can play the game (bot_skill)."""

VOICES = {
    "train": ["a game producer writing a ticket", "a game designer with exact numbers", "a short chat message from the "
              "team lead", "a QA engineer's bug report with steps", "an artist's request", "a non-native English speaker "
              "with small mistakes", "a player's feedback turned into a task"],
    "test": ["a Slack message written in a hurry", "a formal change request", "a sprint board card title plus one "
             "sentence", "a player review quoted by the community manager", "a vague idea from the studio owner"],
}
PER_CELL = {"train": 18, "test": 5}

GEN_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["tasks"],
              "properties": {"tasks": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["difficulty", "text"],
                  "properties": {"difficulty": {"type": "string", "enum": DIFFICULTIES}, "text": {"type": "string"}}}}}}
LABEL_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["labels"],
                "properties": {"labels": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["i", "kind", "difficulty"],
                    "properties": {"i": {"type": "integer"}, "kind": {"type": "string", "enum": KINDS},
                                   "difficulty": {"type": "string", "enum": DIFFICULTIES}}}}}}


async def llm_json(prompt: str, schema: dict, model: str) -> dict:
    opts = ClaudeAgentOptions(model=model, tools=[], permission_mode="dontAsk", setting_sources=[], max_turns=3,
                              env={"CLAUDE_CONFIG_DIR": str(ROOT / ".claude-home")},
                              output_format={"type": "json_schema", "schema": schema})
    out, cost = None, 0.0
    async for msg in query(prompt=prompt, options=opts):
        if isinstance(msg, ResultMessage):
            out, cost = msg.structured_output, msg.total_cost_usd or 0.0
    if out is None:
        raise RuntimeError("no structured output")
    llm_json.cost += cost
    return out


llm_json.cost = 0.0


async def generate(split: str, kind: str, sem) -> list[dict]:
    n = PER_CELL[split]
    prompt = f"""{GAME}

A router sends task requests for this game to AI agents. Its classes:
{CLASSIFY_PROMPT.split('Classify the task.')[1].split('Do not read files')[0].strip()}

Write {n * 3} different task requests of kind "{kind}": {n} easy, {n} medium, {n} hard.
Vary them a lot: the voice ({'; '.join(VOICES[split])}), the length (from 5 words to 5 sentences), what part of the
game they touch, how exact they are. Some should be borderline (could be argued to be another kind) but still mostly
"{kind}". Do not number them, do not mention the kind or the difficulty in the text."""
    async with sem:
        out = await llm_json(prompt, GEN_SCHEMA, "claude-sonnet-5-5")
    return [{"text": t["text"].strip(), "cell_kind": kind, "cell_difficulty": t["difficulty"], "split": split}
            for t in out["tasks"] if t["text"].strip()]


async def label(batch: list[dict], sem) -> None:
    listing = "\n".join(f"[{i}] {r['text']}" for i, r in enumerate(batch))
    prompt = f"""{GAME}

{CLASSIFY_PROMPT}

Classify each of these {len(batch)} tasks on its own. Return one label per task with its number i.

{listing}"""
    async with sem:
        out = await llm_json(prompt, LABEL_SCHEMA, "claude-opus-5-5")
    for lab in out["labels"]:
        if 0 <= lab["i"] < len(batch):
            batch[lab["i"]]["kind"], batch[lab["i"]]["difficulty"] = lab["kind"], lab["difficulty"]


def chat(r: dict) -> dict:
    from tdagents.finetune import to_chat
    return to_chat(r["text"], r["kind"], r["difficulty"])


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw_path = OUT / "raw.jsonl"
    sem = asyncio.Semaphore(4)
    if raw_path.exists():
        rows = [json.loads(l) for l in raw_path.read_text().splitlines()]
    else:
        parts = await asyncio.gather(*[generate(s, k, sem) for s in ("train", "test") for k in KINDS])
        rows = [r for p in parts for r in p]
        seen, uniq = set(), []
        for r in rows:
            key = r["text"].lower()
            if key not in seen:
                seen.add(key)
                uniq.append(r)
        rows = uniq
        random.Random(7).shuffle(rows)
        batches = [rows[i:i + 50] for i in range(0, len(rows), 50)]
        await asyncio.gather(*[label(b, sem) for b in batches])
        rows = [r for r in rows if r.get("kind")]
        raw_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    train = [r for r in rows if r["split"] == "train"]
    test = [r for r in rows if r["split"] == "test"]
    random.Random(11).shuffle(train)
    n_valid = max(20, len(train) // 10)
    valid, train = train[:n_valid], train[n_valid:]
    for name, part in (("train", train), ("valid", valid)):
        (OUT / f"{name}.jsonl").write_text("".join(json.dumps(chat(r), ensure_ascii=False) + "\n" for r in part))
    (OUT / "test_tasks.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in test))
    agree_k = sum(r["kind"] == r["cell_kind"] for r in rows) / len(rows)
    agree_d = sum(r["difficulty"] == r["cell_difficulty"] for r in rows) / len(rows)
    stats = {"rows": len(rows), "train": len(train), "valid": len(valid), "test": len(test),
             "teacher_agrees_with_cell_kind": round(agree_k, 3), "teacher_agrees_with_cell_difficulty": round(agree_d, 3),
             "labels": {k: sum(r["kind"] == k for r in rows) for k in KINDS},
             "cost_usd": round(llm_json.cost, 3)}
    (OUT / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
