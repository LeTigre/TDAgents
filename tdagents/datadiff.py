"""Compare two game-data dumps leaf by leaf: what QA needs to see instead of a noisy YAML diff."""
from __future__ import annotations

import json


def flatten(x, prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    if isinstance(x, dict):
        for k, v in x.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(x, list) and x and all(isinstance(v, (dict, list)) for v in x):
        for i, v in enumerate(x):
            out.update(flatten(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = x
    return out


def data_diff(before: dict, after: dict, limit: int = 120) -> list[str]:
    a, b = flatten(before or {}), flatten(after or {})
    lines = []
    for k in sorted(set(a) | set(b)):
        if a.get(k, "<none>") != b.get(k, "<none>"):
            old = json.dumps(a[k], ensure_ascii=False) if k in a else "(new)"
            new = json.dumps(b[k], ensure_ascii=False) if k in b else "(removed)"
            lines.append(f"{k}: {old} -> {new}")
    if len(lines) > limit:
        lines = lines[:limit] + [f"... and {len(lines) - limit} more"]
    return lines


def format_data_diff(before: dict, after: dict) -> str:
    lines = data_diff(before, after)
    head = "GAME DATA CHANGES since the task started (scene, prefabs, materials; everything else is unchanged):"
    return head + "\n" + ("\n".join("  " + x for x in lines) if lines else "  (none)")
