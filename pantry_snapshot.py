#!/usr/bin/env python3
"""
pantry_snapshot.py — Generate pantry_snapshot.json for MealAgent.

Reads the current pantry state and writes a fresh pantry_snapshot.json
listing every tracked staple by name, split into what's on hand and what's
tracked but used up, each grouped by category:

    {
      "in_stock":     {"spices": ["cumin", "garam masala"], ...},
      "out_of_stock": {"oils":   ["sesame oil"], ...}
    }

The planner needs both halves. "in_stock" is what it can use freely.
"out_of_stock" tells it which names the pantry already tracks, so a staple
that needs buying is written with its exact pantry key (not "frozen shelled
edamame" for "frozen edamame") and lands in the restock section instead of
being bought as fresh and never flipped back to "have".

meal_planner.py calls main() automatically before each run; it can also be
run on its own:
    python pantry_snapshot.py

Output file: pantry_snapshot.json (same directory as this script).
"""

from pathlib import Path

from jsonio import write_json
from pantry import load_pantry

SNAPSHOT_FILE = Path(__file__).parent / "pantry_snapshot.json"


def _group(items: list[tuple[str, str]]) -> dict[str, list[str]]:
    """[(name, category), ...] -> {category: sorted names}, categories sorted."""
    grouped: dict[str, list[str]] = {}
    for name, category in items:
        grouped.setdefault(category, []).append(name)
    return {cat: sorted(names) for cat, names in sorted(grouped.items())}


def generate_snapshot() -> dict[str, dict[str, list[str]]]:
    """Build the snapshot: in_stock / out_of_stock -> category -> names."""
    have, out = [], []
    for name, data in load_pantry().items():
        entry = (name, data.get("category", "uncategorized"))
        (have if data.get("status") == "have" else out).append(entry)
    return {"in_stock": _group(have), "out_of_stock": _group(out)}


def main() -> None:
    snapshot = generate_snapshot()
    write_json(SNAPSHOT_FILE, snapshot)

    have = sum(len(v) for v in snapshot["in_stock"].values())
    out = sum(len(v) for v in snapshot["out_of_stock"].values())
    print(f"pantry_snapshot.json written — {have} in stock, {out} out of stock.")
    if have + out == 0:
        print("Warning: snapshot is empty. pantry.json may not exist yet.")
    elif have == 0:
        print("Warning: no staples in stock. Every staple the plan uses will be a restock.")


if __name__ == "__main__":
    main()
