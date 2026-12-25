#!/usr/bin/env python3
"""
feedback.py — Close the loop on an order.

Takes the meal plan produced by meal_planner.py (meal_plan.json), appends it to
feedback.json as a new entry in "orders", and prompts the user for their
feedback on it.

The appended entry matches the feedback.json schema:

    {
      "planned_on":  "2026-10-02",                   # date meal_plan.json was generated
      "days":        7,                              # how long the order was meant to last
      "meals":       ["Beef and Bean Chili", ...],   # meal names only
      "other_items": ["whole milk", ...],            # other item names only
      "notes":       "...",                          # copied from the meal plan
      "feedback":    "..."                           # collected from the user
    }

planned_on lets the planner judge recency by date rather than by counting
entries, which would hide a long break. Entries recorded before the field
existed have no date. Files from before orders replaced weeks have a "weeks"
key; they're read as 7-day orders and rewritten the next time one is recorded.

Run interactively once the food is mostly eaten:

    python feedback.py

Or non-interactively (e.g. from a wrapper script):

    python feedback.py --feedback "Chili was great, salmon was dry."
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from errors import MealAgentError
from jsonio import write_json
from paths import DATA_DIR

BASE = DATA_DIR
MEAL_PLAN_FILE = BASE / "meal_plan.json"
FEEDBACK_FILE = BASE / "feedback.json"
DEFAULT_DAYS = 7  # orders from before the length was recorded were for a week


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_meal_plan(path: Path) -> dict:
    """Read and lightly validate the meal plan."""
    if not path.exists():
        raise MealAgentError(f"{path.name} not found — run meal_planner.py first.")

    try:
        with path.open(encoding="utf-8") as f:
            plan = json.load(f)
    except json.JSONDecodeError as e:
        raise MealAgentError(f"{path.name} is not valid JSON:\n{e}") from e

    if not isinstance(plan, dict) or "meals" not in plan:
        raise MealAgentError(
            f"{path.name} does not look like a meal plan (no 'meals' key)."
        )

    return plan


def load_feedback(path: Path) -> dict:
    """Read feedback history, creating an empty structure if the file is absent."""
    if not path.exists():
        return {"orders": []}

    try:
        with path.open(encoding="utf-8") as f:
            history = json.load(f)
    except json.JSONDecodeError as e:
        raise MealAgentError(
            f"{path.name} is not valid JSON:\n{e}\n"
            "Refusing to overwrite it — fix the file by hand first."
        ) from e

    if not isinstance(history, dict):
        raise MealAgentError(f"{path.name} should contain a JSON object.")

    if "orders" not in history:
        history["orders"] = history.pop("weeks", [])
    if not isinstance(history["orders"], list):
        raise MealAgentError(f"'orders' in {path.name} should be a list.")
    for entry in history["orders"]:
        entry.setdefault("days", DEFAULT_DAYS)

    return history


def save_feedback(path: Path, history: dict) -> None:
    """Write feedback history back out, atomically."""
    write_json(path, history)


def plan_date(path: Path) -> str:
    """The day the meal plan was generated: its file's modification date.

    meal_planner.py writes the file once and nothing else touches it, so its
    mtime is the plan's creation date.
    """
    return date.fromtimestamp(path.stat().st_mtime).isoformat()


def names_from(entries, label: str) -> list[str]:
    """Pull the 'name' field out of a list of meal-plan objects."""
    names = []
    for entry in entries or []:
        if isinstance(entry, dict) and entry.get("name"):
            names.append(str(entry["name"]).strip())
        elif isinstance(entry, str):
            names.append(entry.strip())
        else:
            print(f"[warn] skipping malformed {label} entry: {entry!r}")
    return names


def build_entry(plan: dict, planned_on: str | None = None) -> dict:
    """Convert a meal plan into a feedback.json entry (feedback left blank)."""
    entry = {"planned_on": planned_on} if planned_on else {}
    return entry | {
        "days": (plan.get("order") or {}).get("days", DEFAULT_DAYS),
        "meals": names_from(plan.get("meals"), "meal"),
        "other_items": names_from(plan.get("other_items"), "other item"),
        "notes": str(plan.get("notes", "")).strip(),
        "feedback": "",
    }


NO_REPEAT_DAYS = 14
LOVED_ONLY_DAYS = 56


def repeat_rule(age: int, days: int) -> str:
    """Whether meals from an order planned `age` days ago may come back."""
    if age <= max(NO_REPEAT_DAYS, days):
        return "do not repeat"
    if age <= LOVED_ONLY_DAYS:
        return "repeat only if the feedback loved it"
    return "free to repeat"


def past_orders(history: dict, today: date) -> list[dict]:
    """The history with ages and repeat rules worked out, newest first.

    An undated order is at least as old as the next dated one after it.
    """
    out, later = [], None
    for entry in reversed(history["orders"]):
        planned_on = entry.get("planned_on")
        later = planned_on or later
        age = max(0, (today - date.fromisoformat(later)).days) if later else None
        out.append({
            "age": age, "dated": bool(planned_on), "days": entry["days"],
            "rule": repeat_rule(age, entry["days"]) if later else "date unknown, avoid repeating",
            "meals": entry.get("meals", []), "other_items": entry.get("other_items", []),
            "feedback": entry.get("feedback", ""),
        })
    return out


def already_recorded(history: dict, entry: dict) -> bool:
    """True if the most recent recorded order has the same meals as this plan."""
    orders = history.get("orders", [])
    if not orders:
        return False
    return orders[-1].get("meals") == entry["meals"]


def prepare_entry(
    plan_path: Path, history_path: Path, *, force: bool = False
) -> tuple[dict, dict]:
    """Load the history and build this plan's entry. Writes nothing.

    Returns (history, entry); raises if there is nothing to record or the plan
    is already the latest entry (unless force).
    """
    plan = load_meal_plan(plan_path)
    history = load_feedback(history_path)
    entry = build_entry(plan, planned_on=plan_date(plan_path))

    if not entry["meals"]:
        raise MealAgentError("Meal plan contains no meals — nothing to record.")
    if already_recorded(history, entry) and not force:
        raise MealAgentError(
            f"The last entry in {history_path.name} already has "
            "these exact meals.\n"
            "        This plan looks like it was recorded already. "
            "Use --force to append anyway."
        )
    return history, entry


def record_order(plan_path: Path, history_path: Path, text: str) -> dict:
    """Append the current plan plus the user's feedback to the history."""
    history, entry = prepare_entry(plan_path, history_path)
    entry["feedback"] = text.strip()
    history["orders"].append(entry)
    save_feedback(history_path, history)
    return entry


def prompt_for_feedback(entry: dict) -> str:
    """Show the order, then collect free-text feedback from the user."""
    print("\n" + "=" * 60)
    print("THIS ORDER'S PLAN")
    print("=" * 60)
    for name in entry["meals"]:
        print(f"  • {name}")
    if entry["other_items"]:
        print("\n  other items: " + ", ".join(entry["other_items"]))
    print("=" * 60)

    print(
        "\nHow did the order go? What worked, what didn't, anything to change"
        "\nnext time. Blank line to finish, Ctrl-C to abort.\n"
    )

    lines: list[str] = []
    while True:
        try:
            line = input("> " if not lines else "  ")
        except EOFError:
            break
        except KeyboardInterrupt:
            print("\nAborted — nothing written.")
            sys.exit(1)

        if not line.strip():
            break
        lines.append(line.strip())

    return " ".join(lines).strip()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        prog="feedback.py",
        description=(
            "Append the current meal plan to the feedback history and record "
            "how it went."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  %(prog)s
  %(prog)s --feedback "Chili needed more heat; potatoes undercooked."
  %(prog)s --skip-feedback              # record the plan now, rate it later
  %(prog)s --dry-run                    # print the entry without writing
""",
    )
    parser.add_argument(
        "--meal-plan", metavar="PATH", type=Path, default=MEAL_PLAN_FILE,
        help="Meal plan to record (default: meal_plan.json)"
    )
    parser.add_argument(
        "--feedback-file", metavar="PATH", type=Path, default=FEEDBACK_FILE,
        help="Feedback history to append to (default: feedback.json)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--feedback", metavar="TEXT",
        help="Feedback text, supplied non-interactively"
    )
    mode.add_argument(
        "--skip-feedback", action="store_true",
        help="Record the order with an empty feedback field"
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Append even if this plan looks like it was already recorded"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show the entry that would be added without writing anything"
    )
    args = parser.parse_args()

    try:
        history, entry = prepare_entry(
            args.meal_plan, args.feedback_file, force=args.force)
    except MealAgentError as e:
        print(f"[error] {e}")
        sys.exit(1)
    if not args.feedback_file.exists():
        print(f"[info] {args.feedback_file.name} not found — starting a new history.")

    if args.feedback is not None:
        entry["feedback"] = args.feedback.strip()
    elif args.skip_feedback:
        entry["feedback"] = ""
    else:
        entry["feedback"] = prompt_for_feedback(entry)
        if not entry["feedback"]:
            print("[warn] No feedback given — recording the order with it blank.")

    if args.dry_run:
        print("\n[dry-run] Would append to "
              f"{args.feedback_file.name}:\n")
        print(json.dumps(entry, indent=2, ensure_ascii=False))
        return

    history["orders"].append(entry)
    save_feedback(args.feedback_file, history)

    print(
        f"\nRecorded order {len(history['orders'])} in "
        f"{args.feedback_file.name} "
        f"({len(entry['meals'])} meal(s), "
        f"{len(entry['other_items'])} other item(s))."
    )
    if entry["feedback"]:
        print("The next plan will take this feedback into account.")


if __name__ == "__main__":
    main()
