"""Paths and settings. Everything can be overridden with environment variables."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNITY_BIN = os.environ.get(
    "TD_UNITY_BIN",
    "/Applications/Unity/Hub/Editor/6000.6.2f1/Unity.app/Contents/MacOS/Unity",
)
# The Unity project the agents work on (a copy, never the original game).
WORKSPACE = Path(os.environ.get("TD_WORKSPACE", ROOT / "workspace" / "TowerDefence")).resolve()
RUNS_DIR = Path(os.environ.get("TD_RUNS", ROOT / "runs")).resolve()
# "unity" = real Unity in batchmode, "fake" = offline simulator for CI / Docker.
BACKEND = os.environ.get("TD_BACKEND", "unity")
MAIN_SCENE = "Assets/Scenes/TowerPlacement.unity"

# Models per role (override with TD_MODEL_<ROLE>).
MODELS = {
    "planner": os.environ.get("TD_MODEL_PLANNER", "claude-opus-5-5"),
    "artist": os.environ.get("TD_MODEL_ARTIST", "claude-opus-5-5"),
    "coder": os.environ.get("TD_MODEL_CODER", "claude-opus-5-5"),
    "balancer": os.environ.get("TD_MODEL_BALANCER", "claude-opus-5-5"),
    "level_designer": os.environ.get("TD_MODEL_LEVEL_DESIGNER", "claude-opus-5-5"),
    "qa": os.environ.get("TD_MODEL_QA", "claude-opus-5-5"),
}
