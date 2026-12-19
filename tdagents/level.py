"""Level layout rules and numbers, shared by the MCP tools, the fake game, the grader and the tests.

The build field is a grid (12 x 8 cells of 5 units). Enemies come in from the forest on the left on a fixed row
and leave to the right on another fixed row; between them the road is a chain of straight legs that turn at
corner cells. A layout is that list of corner cells [[col, row], ...]. Rules that keep the game playable and
the road readable:
  - the first corner is on the entry row, the last on the exit row (the forest parts stay as they are);
  - every corner is a real turn: legs alternate horizontal / vertical, starting and ending horizontal;
  - the road never crosses or touches itself side by side (a one-cell gap of buildable ground between legs);
  - every road cell is inside the grid.
"""
from __future__ import annotations

Cell = tuple[int, int]


def _cell_of(level: dict, x: float, z: float) -> Cell:
    ox, oz = level["grid_origin"]
    s = level["cell_size"]
    return int((x - ox) // s), int((z - oz) // s)


def entry_exit_rows(level: dict) -> tuple[int, int]:
    pts = level["path_points"]
    return _cell_of(level, 0, pts[0][1])[1], _cell_of(level, 0, pts[-1][1])[1]


def corners_now(level: dict) -> list[list[int]]:
    """The current layout as corner cells (the path points between the forest entry and exit)."""
    return [list(_cell_of(level, x, z)) for x, z in level["path_points"][1:-1]]


def center(level: dict, c: int, r: int) -> tuple[float, float]:
    ox, oz = level["grid_origin"]
    s = level["cell_size"]
    return ox + (c + 0.5) * s, oz + (r + 0.5) * s


def road_cells(level: dict, corners: list) -> list[Cell]:
    """Grid cells the road covers, in walking order (entry -> exit). Assumes valid corners."""
    w, _ = level["grid_size"]
    entry, exit_ = entry_exit_rows(level)
    chain = [(0, entry)] + [tuple(c) for c in corners] + [(w - 1, exit_)]
    cells: list[Cell] = []
    for (c0, r0), (c1, r1) in zip(chain, chain[1:]):
        dc, dr = (c1 > c0) - (c1 < c0), (r1 > r0) - (r1 < r0)
        c, r = c0, r0
        if not cells or cells[-1] != (c, r):
            cells.append((c, r))
        while (c, r) != (c1, r1):
            c, r = c + dc, r + dr
            cells.append((c, r))
    return cells


def validate(level: dict, corners: list) -> list[str]:
    """Problems with a layout, in words an agent can act on; [] = valid."""
    w, h = level["grid_size"]
    entry, exit_ = entry_exit_rows(level)
    errs: list[str] = []
    try:
        corners = [[int(c), int(r)] for c, r in corners]
    except (TypeError, ValueError):
        return ["corners must be a list of [col, row] pairs of integers"]
    if len(corners) < 2 or len(corners) % 2:
        errs.append(f"need an even number of corners (2, 4, 6, ...): the road enters and leaves horizontally, got {len(corners)}")
    for i, (c, r) in enumerate(corners):
        if not (0 <= c < w and 0 <= r < h):
            errs.append(f"corner {i} {[c, r]} is outside the grid (cols 0..{w - 1}, rows 0..{h - 1})")
    if errs:
        return errs
    if corners[0][1] != entry:
        errs.append(f"the first corner must be on the entry row {entry} (the road comes in from the left there), got row {corners[0][1]}")
    if corners[-1][1] != exit_:
        errs.append(f"the last corner must be on the exit row {exit_} (the road leaves to the right there), got row {corners[-1][1]}")
    chain = [[-1, entry]] + corners + [[w, exit_]]
    for i in range(1, len(chain) - 1):
        a, b, c = chain[i - 1], chain[i], chain[i + 1]
        if a == b or b == c:
            errs.append(f"corner {i - 1} {b} repeats the previous point")
            continue
        horiz_in = a[1] == b[1]
        horiz_out = b[1] == c[1]
        if not (horiz_in or a[0] == b[0]) or not (horiz_out or b[0] == c[0]):
            errs.append(f"corner {i - 1} {b}: legs must be straight (same row or same column as the previous corner)")
        elif horiz_in == horiz_out:
            errs.append(f"corner {i - 1} {b} is not a turn: the road goes straight through it, drop it")
    if corners[0][0] == 0 or corners[-1][0] == w - 1:
        errs.append("the first corner must not be in column 0 and the last not in the last column (leave a straight piece at the edges)")
    if errs:
        return errs
    cells = road_cells(level, corners)
    seen: dict[Cell, int] = {}
    for i, cell in enumerate(cells):
        if cell in seen:
            errs.append(f"the road crosses itself at cell {list(cell)}")
            return errs
        seen[cell] = i
    for i, (c, r) in enumerate(cells):
        for n in ((c + 1, r), (c - 1, r), (c, r + 1), (c, r - 1)):
            j = seen.get(n)
            if j is not None and abs(j - i) > 1:
                errs.append(f"the road touches itself side by side at cells {[c, r]} and {list(n)}: leave a free cell between legs")
                return errs
    return errs


def metrics(level: dict, corners: list) -> dict:
    """Numbers a designer and a grader care about. Road length is counted inside the build field
    (the forest parts never change)."""
    w, h = level["grid_size"]
    s = level["cell_size"]
    cells = road_cells(level, corners)
    return {"corners": len(corners), "road_cells": len(cells), "buildable_cells": w * h - len(cells),
            "road_length_in_field": round(len(cells) * s, 1),
            "cells_next_to_road": len({n for c, r in cells for n in ((c + 1, r), (c - 1, r), (c, r + 1), (c, r - 1),
                                                                    (c + 1, r + 1), (c - 1, r - 1), (c + 1, r - 1), (c - 1, r + 1))
                                        if 0 <= n[0] < w and 0 <= n[1] < h and n not in set(cells)})}


def ascii_map(level: dict, corners: list) -> str:
    """Top row first. # road, + corner, . buildable; > where the road enters, > where it leaves."""
    w, h = level["grid_size"]
    entry, exit_ = entry_exit_rows(level)
    cells = set(road_cells(level, corners))
    cs = {tuple(c) for c in corners}
    out = ["     " + "".join(str(c % 10) for c in range(w))]
    for r in range(h - 1, -1, -1):
        row = "".join("+" if (c, r) in cs else "#" if (c, r) in cells else "." for c in range(w))
        out.append(f"r{r:<2} {'>' if r == entry else ' '}{row}{'>' if r == exit_ else ''}")
    return "\n".join(out)


def describe(level: dict, corners: list | None = None) -> dict:
    corners = corners_now(level) if corners is None else corners
    errs = validate(level, corners)
    d = {"corner_cells": corners, "problems": errs}
    if not errs:
        d.update(metrics(level, corners))
        d["map"] = ascii_map(level, corners)
    if "paint_agrees" in level:
        d["terrain_paint_agrees_with_road"] = level["paint_agrees"]
        d["paint_map"] = level.get("paint_map")
    return d
