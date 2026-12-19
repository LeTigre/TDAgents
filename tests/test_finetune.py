"""Fine-tuned router: data format, answer parsing, and the orchestrator path with a stubbed local model."""
import asyncio
import json

from tdagents import finetune, router


def test_chat_example_has_the_router_prompt_and_a_json_answer():
    ex = finetune.to_chat("Make Ice cheaper", "data", "easy")
    roles = [m["role"] for m in ex["messages"]]
    assert roles == ["system", "user", "assistant"]
    assert "Classify the task" in ex["messages"][0]["content"]
    assert json.loads(ex["messages"][2]["content"]) == {"kind": "data", "difficulty": "easy"}


def test_parse_answer_accepts_only_known_labels():
    assert finetune.parse_answer('<think>\n\n</think>\n\n{"kind": "level", "difficulty": "hard"}') == ("level", "hard")
    assert finetune.parse_answer('{"kind": "music", "difficulty": "hard"}') is None
    assert finetune.parse_answer("data, easy") is None


def test_route_uses_the_local_model_when_asked(monkeypatch):
    class Stub:
        def classify(self, task):
            return "bugfix", "hard", "local model stub"
    monkeypatch.setenv("TD_ROUTER", "local")
    monkeypatch.setattr(finetune.LocalRouter, "get", classmethod(lambda cls, adapter=None: Stub()))
    rt = asyncio.run(router.route("lives never go down"))
    assert rt.by == "local" and rt.kind == "bugfix" and rt.models["coder"] == router.SONNET and rt.cost_usd == 0


def test_score_counts_model_choice_not_only_exact_labels():
    rows = [{"kind": "data", "difficulty": "easy"}, {"kind": "code", "difficulty": "hard"}]
    s = finetune._score(rows, [("content", "easy"), ("code", "hard")], [5, 7])
    assert s["kind"] == 0.5 and s["same_models"] == 1.0      # data/easy and content/easy get the same models
