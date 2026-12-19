import os
import sys
import tempfile
from pathlib import Path

# tests never touch the real Unity copy, the real memory or a real model
_tmp = Path(tempfile.mkdtemp(prefix="tdagents-tests-"))
os.environ.setdefault("TD_BACKEND", "fake")
os.environ["TD_WORKSPACE"] = str(_tmp / "workspace" / "TowerDefence")
os.environ["TD_MEMORY_DB"] = str(_tmp / "memory.db")
os.environ["TD_EMBEDDER"] = "hash"
os.environ["TD_ART_BACKEND"] = "fake"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
