"""MCP server "memory": semantic search over past tasks and the game's code (RAG for the agents).

Run:  python -m tdagents.memory_server        (stdio transport)
"""
from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from . import config
from .memory import Memory

mcp = MCPServer("memory", instructions="Search the team's memory: past tasks (what was asked, planned, changed, "
                                        "what QA said) and chunks of the game's C# code, by meaning.")
_mem: Memory | None = None


def mem() -> Memory:
    global _mem
    if _mem is None:
        _mem = Memory()
        _mem.index_code(config.WORKSPACE)
    return _mem


@mcp.tool()
def search_memory(query: str, kind: str = "task", k: int = 5) -> str:
    """Semantic search (by meaning, not exact words). kind="task": past tasks of this team with their plan,
    changed files, QA problems and whether they succeeded. kind="code": the most relevant ~40-line chunks
    of the game's C# scripts (path:line + text), handy to find where something is implemented."""
    if kind not in ("task", "code"):
        return json.dumps({"error": "kind must be task or code"})
    hits = mem().search(query, k=max(1, min(int(k), 10)), kind=kind)
    return json.dumps({"embedder": mem().emb.name, "hits": hits}, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    mcp.run()
