#!/usr/bin/env python3
"""
MealAgent — Meal Planner
Run: python meal_planner.py

Output is obtained via structured outputs: the MealPlan JSON schema is passed
as `output_config.format`, and the API constrains generation to it. The
staple/quantity rule is part of that schema (StapleItem | FreshItem), so a plan
that breaks it cannot be generated. The response is a single JSON text block,
revalidated locally with Pydantic.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Literal

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

import feedback
import pantry
import pantry_snapshot
from errors import MealAgentError
from jsonio import write_json

load_dotenv()

MODEL = "claude-sonnet-5-5"
# Sonnet 5.5 always thinks, and thinking tokens count against this cap.
MAX_TOKENS = 16000
# 2 meal-prep + 2 quick meals, per preferences.md. Used only for a warning.
EXPECTED_MEALS = 4

# ── Pydantic models ───────────────────────────────────────────────────────────
# Field descriptions are surfaced to the model through the output schema, so
# keep them accurate — they are load-bearing prompt text, not just docs.
#
# Every model forbids extra keys (-> additionalProperties: false) and has no
# defaults (-> every property required), as structured outputs expects.

ITEM_NAME_DESCRIPTION = (
    "Simplest common name for the item. If it corresponds to a pantry staple, "
    "use the exact name as it appears in pantry_snapshot.json (in_stock or "
    "out_of_stock)."
)

class StapleItem(BaseModel):
    """A reusable pantry-type item. The pantry tracks presence, not amounts."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description=ITEM_NAME_DESCRIPTION)
    quantity: None = Field(description="Always null for staples.")
    is_staple: Literal[True] = Field(
        description=(
            "Staple: a reusable pantry-type item (spice, oil, vinegar, sauce, "
            "condiment, dry good, baking supply, frozen bulk) that lasts beyond "
            "this week, whether or not it appears in the pantry snapshot."
        )
    )

class FreshItem(BaseModel):
    """Anything consumed within the week. Always carries a quantity."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description=ITEM_NAME_DESCRIPTION)
    quantity: str = Field(
        description='Amount with units (e.g. "400g", "2 fillets", "1 head").'
    )
    is_staple: Literal[False] = Field(
        description=(
            "Not a staple: produce, meat, fish, dairy, snacks, beverages, and "
            "anything else used up this week."
        )
    )

    # The API can't enforce minLength, so non-empty is checked here.
    @field_validator("quantity")
    @classmethod
    def _quantity_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("fresh item needs a quantity")
        return v

# Staple or fresh, never a mix: emitted as anyOf in the JSON schema.
PlanItem = StapleItem | FreshItem

class Meal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Dish name.")
    estimated_calories: int | None = Field(
        description="Realistic calories per serving, for the stated serving size.",
    )
    servings: int = Field(description="Number of servings this meal produces.")
    ingredients: list[PlanItem]

class MealPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meals: list[Meal]
    other_items: list[PlanItem] = Field(
        description="Snacks, beverages, and other non-meal items."
    )
    notes: str = Field(
        description=(
            "Short plain-language paragraph explaining why this set of meals "
            "was chosen: what the feedback and pantry state guided you toward, "
            "what you avoided and why, and how the rotation was handled."
        )
    )

# ── Output format ─────────────────────────────────────────────────────────────

def build_output_format() -> dict:
    """Derive the output schema from the Pydantic model so the two cannot drift.

    Passed to the API as-is rather than through the SDK's messages.parse():
    the SDK's schema transform moves `const` into the description, which would
    turn the is_staple rule back into a mere hint.
    """
    return {"type": "json_schema", "schema": MealPlan.model_json_schema()}

# ── Helpers ───────────────────────────────────────────────────────────────────

BASE = Path(__file__).parent

def read_text(filename: str) -> str | None:
    p = BASE / filename
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8")

def read_json(filename: str) -> dict | list | None:
    p = BASE / filename
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))

# ── Build user message ────────────────────────────────────────────────────────

def build_user_message(today: date | None = None) -> str:
    today = today or date.today()
    # The planner judges recency from feedback.json's planned_on dates.
    parts = [f"## Today's date\n\n{today.isoformat()}"]

    preferences = read_text("preferences.md")
    if preferences:
        parts.append(f"## preferences.md\n\n{preferences}")
    else:
        print("[warn] preferences.md not found")

    snapshot = read_json("pantry_snapshot.json")
    if snapshot is not None:
        parts.append(f"## pantry_snapshot.json\n\n{json.dumps(snapshot, indent=2)}")
    else:
        print("[warn] pantry_snapshot.json not found — telling model to assume fully stocked")
        parts.append("## pantry_snapshot.json\n\nFile not present. Assume all common staples are in stock.")

    history = read_json("feedback.json")
    if history is not None:
        parts.append(f"## feedback.json\n\n{json.dumps(history, indent=2)}")
    else:
        print("[warn] feedback.json not found — no history to work from")
        parts.append("## feedback.json\n\nNo feedback history yet.")

    parts.append("Generate this week's meal plan now.")
    return "\n\n---\n\n".join(parts)

# ── Response extraction ───────────────────────────────────────────────────────

def extract_plan_text(response) -> str:
    """Return the JSON text of the plan; raise on an unusable response.

    The schema is only guaranteed when generation finished normally: a
    max_tokens cut-off or a refusal can leave partial or non-matching output.
    Never index content[0] directly — thinking blocks come first.
    """
    if response.stop_reason == "max_tokens":
        raise MealAgentError(
            f"Hit the {MAX_TOKENS} token cap mid-plan. "
            "Raise MAX_TOKENS and retry."
        )
    if response.stop_reason == "refusal":
        raise MealAgentError(
            f"The model declined the request: {response.stop_details}")

    text = "".join(b.text for b in response.content if b.type == "text")
    if not text:
        raise MealAgentError(
            f"No plan text in response (stop_reason: {response.stop_reason}).")
    return text

# ── Guards and checks ─────────────────────────────────────────────────────────

def check_previous_plan_recorded() -> None:
    """Refuse to overwrite a meal_plan.json that feedback.py hasn't recorded.

    meal_plan.json is the only copy of the plan until feedback.py appends it
    to feedback.json, so overwriting it first loses that week from history.
    """
    plan_file = BASE / "meal_plan.json"
    if not plan_file.exists():
        return
    plan = feedback.load_meal_plan(plan_file)
    history = feedback.load_feedback(feedback.FEEDBACK_FILE)
    if feedback.already_recorded(history, feedback.build_week(plan)):
        return
    raise MealAgentError(
        "meal_plan.json holds a plan that isn't in feedback.json yet.\n"
        "        Run feedback.py to record it first, or pass --force to "
        "overwrite it."
    )

def plan_warnings(plan: MealPlan) -> list[str]:
    """Describe invariant violations the schema can't express."""
    pantry_keys = set(pantry.load_pantry())
    warnings = []

    if len(plan.meals) != EXPECTED_MEALS:
        warnings.append(f"{len(plan.meals)} meals planned, expected {EXPECTED_MEALS}")

    # The staple/quantity invariant is enforced by the schema itself
    # (StapleItem | FreshItem); only naming drift is left to check here.
    items = [(ing, meal.name) for meal in plan.meals for ing in meal.ingredients]
    items += [(item, "other items") for item in plan.other_items]
    for item, source in items:
        name = pantry.normalize(item.name)
        if name in pantry_keys:
            continue
        near = pantry.find_near_matches(name, pantry_keys)
        hint = f" — pantry has {', '.join(repr(k) for k in near)}" if near else ""
        if item.is_staple:
            warnings.append(f"'{item.name}' in {source}: staple isn't a pantry key{hint}")
        elif near:
            warnings.append(f"'{item.name}' in {source}: fresh, but close to a staple{hint}")

    return warnings

def warn_on_plan_issues(plan: MealPlan) -> None:
    for w in plan_warnings(plan):
        print(f"[warn] {w}")

# ── Generation ────────────────────────────────────────────────────────────────

def generate_plan(*, force: bool = False, client=None) -> MealPlan:
    """Generate, validate and save this week's plan. Makes one paid API call.

    meal_plan.json is only written once the new plan has validated, so any
    failure leaves the previous plan in place.
    """
    if not force:
        check_previous_plan_recorded()

    system_prompt = read_text("meal_planner_prompt.md")
    if not system_prompt:
        raise MealAgentError("meal_planner_prompt.md not found — cannot continue")

    # build pantry snapshot
    pantry_snapshot.main()
    user_message = build_user_message()

    client = client or anthropic.Anthropic()
    print("Calling Claude API…")

    response = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
        output_config={"format": build_output_format()},
    )

    text = extract_plan_text(response)

    # The API constrains output to the schema; revalidate locally anyway, which
    # also covers the checks the API can't express (non-blank quantity).
    try:
        plan = MealPlan.model_validate_json(text)
    except ValidationError as e:
        raise MealAgentError(
            f"Plan didn't match expected schema:\n{e}",
            detail=f"Raw output:\n{text}",
        ) from e

    # Dump from the validated model so the file always reflects the schema
    # rather than whatever extra keys came back.
    write_json(BASE / "meal_plan.json", plan.model_dump(mode="json"))
    return plan

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="meal_planner.py",
        description="Generate this week's meal plan into meal_plan.json.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Overwrite meal_plan.json even if feedback.py hasn't recorded it",
    )
    args = parser.parse_args()

    try:
        plan = generate_plan(force=args.force)
    except MealAgentError as e:
        print(f"[error] {e}")
        if e.detail:
            print(f"\n{e.detail}")
        sys.exit(1)

    print(f"Saved → {BASE / 'meal_plan.json'}\n")
    warn_on_plan_issues(plan)

    # Print readable summary
    print("=" * 52)
    print("MEALS THIS WEEK")
    print("=" * 52)
    for meal in plan.meals:
        cal = f"  (~{meal.estimated_calories} kcal/serving)" if meal.estimated_calories else ""
        print(f"\n  {meal.name}{cal}")
        for ing in meal.ingredients:
            qty = f" — {ing.quantity}" if ing.quantity else ""
            tag = "  [staple]" if ing.is_staple else ""
            print(f"    • {ing.name}{qty}{tag}")

    print("\n" + "=" * 52)
    print("OTHER ITEMS")
    print("=" * 52)
    for item in plan.other_items:
        qty = f" — {item.quantity}" if item.quantity else ""
        tag = "  [staple]" if item.is_staple else ""
        print(f"  • {item.name}{qty}{tag}")

    print("\n" + "=" * 52)
    print("NOTES")
    print("=" * 52)
    print(f"  {plan.notes}\n")

if __name__ == "__main__":
    main()
