#!/usr/bin/env python3
"""
MealAgent — Meal Planner
Run: python meal_planner.py [--days N] [--note "..."]

Two prompts, with a fixed split:
  system  meal_planner_prompt.md: what must hold whatever the user writes
          (output rules, pantry names, buying rules, defaults for blank answers)
  user    build_user_message(): the user's answers and this order's facts, in
          tagged sections. Code does the scaling and date sums beforehand.

Output is obtained via structured outputs: the MealPlan JSON schema is passed
as `output_config.format`, and the API constrains generation to it. The
staple/quantity rule is part of that schema (StapleItem | FreshItem), so a plan
that breaks it cannot be generated. The response is a single JSON text block,
revalidated locally with Pydantic.
"""

import argparse
import json
import re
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
import preferences
from errors import MealAgentError
from jsonio import write_json

load_dotenv()

# These two only think when asked; every other model on offer does by default.
THINKING = {
    "claude-sonnet-4-6": {"type": "adaptive"},
    "claude-haiku-4-5": {"type": "enabled", "budget_tokens": 16000},
}
# Thinking counts against this cap, and a 7-day plan has used 19,000 tokens.
# Only what's used is billed. The SDK needs streaming for a cap this high.
MAX_TOKENS = 64000

# ── Pydantic models ───────────────────────────────────────────────────────────
# Field descriptions are surfaced to the model through the output schema, so
# keep them accurate — they are load-bearing prompt text, not just docs.
#
# Every model forbids extra keys (-> additionalProperties: false) and has no
# defaults (-> every property required), as structured outputs expects.

ITEM_NAME_DESCRIPTION = (
    "Simplest common name for the item. If it corresponds to a pantry staple, "
    "use the exact name from <pantry> (in_stock or out_of_stock)."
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
            "this order, whether or not it appears in the pantry."
        )
    )

class FreshItem(BaseModel):
    """Anything used up within the order. Always carries a quantity."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description=ITEM_NAME_DESCRIPTION)
    quantity: str = Field(
        description='Amount with units (e.g. "400g", "2 fillets", "1 head").'
    )
    is_staple: Literal[False] = Field(
        description=(
            "Not a staple: produce, meat, fish, dairy, snacks, beverages, and "
            "anything else used up within this order."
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
    meal_type: str = Field(description="Which of this order's meal types it is.")
    estimated_calories: int | None = Field(
        description="Realistic calories per serving, for the stated serving size.",
    )
    servings: int = Field(description="Number of servings this meal produces.")
    ingredients: list[PlanItem] = Field(description=(
        "Everything to buy or take from the pantry for this meal. Leave out food "
        "the user says they already have."))

class MealPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meals: list[Meal]
    other_items: list[PlanItem] = Field(
        description="Snacks, beverages, and other non-meal items."
    )
    notes: str = Field(
        description=(
            "At most 120 words of plain language explaining why this set of meals "
            "was chosen, which ingredients are shared, what is left over, what "
            "to freeze, and anything assumed or not possible."
        )
    )

# ── Output format ─────────────────────────────────────────────────────────────

def build_output_format(meal_types: list[str] | None = None) -> dict:
    """Derive the output schema from the Pydantic model so the two cannot drift.

    Passed to the API as-is rather than through the SDK's messages.parse():
    the SDK's schema transform moves `const` into the description, which would
    turn the is_staple rule back into a mere hint. Given the order's meal
    types, a meal can only be one of those.
    """
    schema = MealPlan.model_json_schema()
    if meal_types:
        schema["$defs"]["Meal"]["properties"]["meal_type"]["enum"] = meal_types
    return {"type": "json_schema", "schema": schema}

# ── Helpers ───────────────────────────────────────────────────────────────────

BASE = Path(__file__).parent

def read_text(filename: str) -> str | None:
    p = BASE / filename
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8")

# ── Build user message ────────────────────────────────────────────────────────

def _clean(text: str) -> str:
    """User or store text that can't be mistaken for one of our section tags."""
    return re.sub(r"<(?=[/a-zA-Z])", "‹", text)

def _answers(pairs: list[tuple[str, str]]) -> str:
    return "\n".join(f"{label}: {_clean(text) if text else '(not answered)'}"
                     for label, text in pairs)

def _preferences_section(profile: preferences.Profile) -> str:
    parts = [_answers([
        ("Usual order length", f"{profile.days} days"),
        ("Allergies and restrictions, for everything", profile.restrictions),
        ("Overall preferences", profile.about),
        ("Daily targets", profile.targets),
    ])]
    for t in profile.meal_types:
        parts.append(f"Meal type: {_clean(t.name)}\n" + _answers([
            ("Cooking style and preferences", t.style),
            ("Dietary needs", t.needs),
            ("Price guide and other requests", t.price),
            ("Example meals", t.examples),
        ]))
    parts.append("Other groceries\n" + _answers([
        ("Example snacks", profile.snacks),
        ("How much to get and price range", profile.snack_amount),
    ]))
    return "\n\n".join(parts)

def _past_orders_section(history: dict, today: date) -> str:
    blocks = []
    for past in feedback.past_orders(history, today):
        when = "Date unknown" if past["age"] is None else (
            f"Planned {'' if past['dated'] else 'at least '}{past['age']} days ago")
        blocks.append("\n".join([
            f"{when}, for {past['days']} days. Meals: {past['rule']}.",
            *(f"- {_clean(m)}" for m in past["meals"]),
            f"Also bought: {_clean(', '.join(past['other_items'])) or 'nothing'}",
            f"Feedback: {_clean(past['feedback']) or '(none given)'}",
        ]))
    return "\n\n".join(blocks) or "No past orders yet."

def _known_products_section(products: dict) -> str:
    return "\n".join(
        f"- {_clean(name)}: {_clean(p['product'])}" + (f", {p['price']}" if p.get("price") else "")
        for name, p in products.items()) or "None yet."

def _this_order_section(brief: dict, today: date) -> str:
    lines = [f"Today's date: {today.isoformat()}",
             f"This order must last: {brief['days']} days",
             "Meals to plan:"]
    lines += [f"- {_clean(m['type'])}: {m['count']}, with {m['servings']} "
              f"serving{'' if m['servings'] == 1 else 's'} each"
              for m in brief["meals"]] or ["- none, only other items"]
    lines.append("Always buy:")
    lines += [f"- {_clean(i['name'])}: {_clean(i['amount'])}" for i in brief["always_buy"]] or ["- nothing"]
    lines.append(f"Budget for the whole order: {'about $%d' % brief['budget'] if brief['budget'] else '(not given)'}")
    lines.append(f"Request for this order: {_clean(brief['note']) or '(none)'}")
    return "\n".join(lines)

def build_user_message(brief: dict, profile: preferences.Profile, snapshot: dict,
                       history: dict, products: dict, today: date | None = None) -> str:
    """Everything the planner is told about this user and this order."""
    today = today or date.today()
    sections = [
        ("preferences", _preferences_section(profile)),
        ("pantry", json.dumps(snapshot, indent=1, ensure_ascii=False)),
        ("past_orders", _past_orders_section(history, today)),
        ("known_products", _known_products_section(products)),
        ("this_order", _this_order_section(brief, today)),
    ]
    return "\n\n".join(f"<{tag}>\n{text}\n</{tag}>" for tag, text in sections) + "\n\nPlan this order."

# ── Calling Claude ──────────────────────────────────────────────────────────

def ask(client, **request):
    """One paid API call, streamed so long answers can't time out."""
    if request["model"] in THINKING:
        request["thinking"] = THINKING[request["model"]]
    try:
        with client.messages.stream(**request) as stream:
            return stream.get_final_message()
    except anthropic.APIStatusError as e:
        if "credit balance" in str(e).lower():
            raise MealAgentError(
                "Your Claude API credit has run out. Add credit under Billing at "
                "platform.claude.com, then try again.") from e
        raise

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

    if response.stop_reason == "schema_enforcement_failed":
        raise MealAgentError(
            "Claude's answer didn't come back in a usable format. Try again, or "
            "choose another model in Preferences.")

    text = "".join(b.text for b in response.content if b.type == "text")
    if not text:
        raise MealAgentError(
            f"No plan text in response (stop_reason: {response.stop_reason}).")
    return text

# ── Guards and checks ─────────────────────────────────────────────────────────

def check_previous_plan_recorded() -> None:
    """Refuse to overwrite a meal_plan.json that feedback.py hasn't recorded.

    meal_plan.json is the only copy of the plan until feedback.py appends it
    to feedback.json, so overwriting it first loses that order from history.
    """
    plan_file = BASE / "meal_plan.json"
    if not plan_file.exists():
        return
    plan = feedback.load_meal_plan(plan_file)
    history = feedback.load_feedback(feedback.FEEDBACK_FILE)
    if feedback.already_recorded(history, feedback.build_entry(plan)):
        return
    raise MealAgentError(
        "meal_plan.json holds a plan that isn't in feedback.json yet.\n"
        "        Run feedback.py to record it first, or pass --force to "
        "overwrite it."
    )

def add_always_buy(plan: MealPlan, brief: dict) -> None:
    """Make sure every "always buy" item is there, in the amount asked for.

    One the pantry tracks is a staple like any other: bought when it's out.
    """
    tracked = pantry.load_pantry()
    for wanted in brief["always_buy"]:
        name = pantry.normalize(wanted["name"])
        if name in tracked:
            item = StapleItem(name=name, quantity=None, is_staple=True)
        else:
            item = FreshItem(name=name, quantity=wanted["amount"], is_staple=False)
        plan.other_items = [i for i in plan.other_items if pantry.normalize(i.name) != name]
        plan.other_items.append(item)

def plan_warnings(plan: MealPlan, brief: dict | None = None) -> list[str]:
    """Describe problems the schema can't prevent."""
    pantry_keys = set(pantry.load_pantry())
    warnings = []

    for wanted in (brief or {}).get("meals", []):
        meals = [m for m in plan.meals if m.meal_type == wanted["type"]]
        if len(meals) != wanted["count"]:
            warnings.append(f"{wanted['type']}: {len(meals)} planned, you asked for {wanted['count']}")
        warnings += [f"{m.name}: makes {m.servings} servings, you asked for {wanted['servings']}"
                     for m in meals if m.servings != wanted["servings"]]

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

def warn_on_plan_issues(plan: MealPlan, brief: dict | None = None) -> None:
    for w in plan_warnings(plan, brief):
        print(f"[warn] {w}")

# ── Generation ────────────────────────────────────────────────────────────────

def generate_plan(brief: dict | None = None, *, force: bool = False, client=None) -> MealPlan:
    """Generate, validate and save an order's plan. Makes one paid API call.

    `brief` comes from preferences.make_brief; without one, it's a usual order.
    It is saved with the plan, as "order". meal_plan.json is only written once the new plan has validated, so any
    failure leaves the previous plan in place.
    """
    import order  # here because order.py uses this module's API helpers

    if not force:
        check_previous_plan_recorded()

    system_prompt = read_text("meal_planner_prompt.md")
    if not system_prompt:
        raise MealAgentError("meal_planner_prompt.md not found — cannot continue")

    profile = preferences.load()
    brief = brief or preferences.make_brief(profile)
    pantry_snapshot.main()
    user_message = build_user_message(
        brief, profile, pantry_snapshot.generate_snapshot(),
        feedback.load_feedback(feedback.FEEDBACK_FILE), order.known_products())

    client = client or anthropic.Anthropic()
    print("Calling Claude API…")

    response = ask(
        client,
        model=profile.planning_model,
        max_tokens=MAX_TOKENS,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
        output_config={"format": build_output_format([m["type"] for m in brief["meals"]])},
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
    add_always_buy(plan, brief)
    write_json(BASE / "meal_plan.json", {"order": brief, **plan.model_dump(mode="json")})
    return plan

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="meal_planner.py",
        description="Plan an order into meal_plan.json, from the answers in profile.json.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Overwrite meal_plan.json even if feedback.py hasn't recorded it",
    )
    parser.add_argument("--days", type=int, metavar="N",
                        help="How long the order must last (default: your usual length)")
    parser.add_argument("--note", default="", metavar="TEXT",
                        help="A request for this order only")
    args = parser.parse_args()

    try:
        brief = preferences.make_brief(preferences.load(), args.days, note=args.note)
        plan = generate_plan(brief, force=args.force)
    except MealAgentError as e:
        print(f"[error] {e}")
        if e.detail:
            print(f"\n{e.detail}")
        sys.exit(1)

    print(f"Saved → {BASE / 'meal_plan.json'}\n")
    warn_on_plan_issues(plan, brief)

    # Print readable summary
    print("=" * 52)
    print(f"MEALS FOR {brief['days']} DAYS")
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
