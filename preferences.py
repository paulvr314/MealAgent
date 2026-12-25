"""
preferences.py — The user's answers, and what one order asks for.

    profile.json   answers from the Preferences page (the Profile model below)
    make_brief()   those answers scaled to one order's length

Amounts in the profile are for a usual order of `days` days. Scaling happens
here, in code, so the page can show the numbers before anything is generated
and the planner never has to do the sum.

The brief is saved inside meal_plan.json as "order", which is how the shopping
list, the checks and the history know what was asked for.
"""

import json
import math
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

import pantry
from errors import MealAgentError
from jsonio import write_json
from paths import CODE_DIR, DATA_DIR

PROFILE_FILE = DATA_DIR / "profile.json"
EXAMPLE_FILE = CODE_DIR / "starter" / "profile.json"

MAX_DAYS = 28
MAX_MEALS = 20
LONG = Field(default="", max_length=4000)
SHORT = Field(default="", max_length=300)

# Models the user can choose: name, then $ per million tokens in and out.
# Only models that cost no more than Opus 5.6 and support structured outputs.
MODELS = {
    "claude-opus-5-6":   ("Opus 5.6", 4, 20),
    "claude-opus-5-5":   ("Opus 5.5", 4, 20),
    "claude-sonnet-5-6": ("Sonnet 5.6", 2, 10),
    "claude-sonnet-5-5": ("Sonnet 5.5", 2, 10),
    "claude-sonnet-5":   ("Sonnet 5", 2, 10),
    "claude-sonnet-4-6": ("Sonnet 4.6", 3, 15),
    "claude-haiku-5-5":  ("Haiku 5.5", 0.10, 0.50),
    "claude-haiku-4-5":  ("Haiku 4.5", 1, 5),
}
PLANNING_MODEL = "claude-opus-5-6"
MATCHING_MODEL = "claude-sonnet-5-6"

# Tokens one call uses, for the price estimates on the page. Planning is for a
# 7-day order: averages from prompt_tests/2026-12-24.md, and a middling guess for
# models not tested. Matching hasn't been measured: input is from the size of a
# real 14-item order, output (which includes thinking) is a guess.
PLANNING_INPUT = 9_600
PLANNING_OUTPUT = {
    "claude-opus-5-6": 6_700,
    "claude-sonnet-5-6": 6_100,
    "claude-sonnet-5-5": 11_600,
    "claude-haiku-5-5": 16_700,
}
UNTESTED_OUTPUT = 10_000
MATCHING_INPUT, MATCHING_OUTPUT = 15_000, 4_000


def call_costs(model: str) -> dict[str, float]:
    """Estimated $ for one planning call and one matching call."""
    _, cost_in, cost_out = MODELS[model]
    planned = PLANNING_OUTPUT.get(model, UNTESTED_OUTPUT)
    return {
        "planning_cost": (PLANNING_INPUT * cost_in + planned * cost_out) / 1e6,
        "matching_cost": (MATCHING_INPUT * cost_in + MATCHING_OUTPUT * cost_out) / 1e6,
    }


class _Answers(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MealType(_Answers):
    name: str = Field(min_length=1, max_length=60)
    count: int = Field(default=2, ge=0, le=14)
    servings: int = Field(default=2, ge=1, le=12)
    style: str = LONG
    needs: str = LONG
    price: str = LONG
    examples: str = LONG


class AlwaysBuy(_Answers):
    name: str = Field(min_length=1, max_length=100)
    amount: str = Field(min_length=1, max_length=60)


class Profile(_Answers):
    """Everything is optional except the order length and the meal counts."""
    days: int = Field(default=7, ge=1, le=MAX_DAYS)
    about: str = LONG
    restrictions: str = LONG
    targets: str = LONG
    budget: float | None = Field(default=None, gt=0, le=10_000)
    meal_types: list[MealType] = Field(
        default_factory=lambda: [MealType(name="Meals", count=3)], max_length=8)
    always_buy: list[AlwaysBuy] = Field(default_factory=list, max_length=40)
    snacks: str = LONG
    snack_amount: str = LONG
    planning_model: str = PLANNING_MODEL
    matching_model: str = MATCHING_MODEL

    @field_validator("planning_model", "matching_model")
    @classmethod
    def _model_offered(cls, model):
        if model not in MODELS:
            raise ValueError("choose one of the listed models")
        return model

    @field_validator("meal_types", "always_buy")
    @classmethod
    def _names_differ(cls, items):
        names = [pantry.normalize(i.name) for i in items]
        if len(set(names)) != len(names):
            raise ValueError("two entries have the same name")
        return items


LABELS = {
    "days": "Usual order length", "budget": "Budget", "meal_types": "Meal types",
    "always_buy": "Always buy", "count": "How many", "servings": "Servings",
    "name": "Name", "amount": "Amount",
    "planning_model": "Meal planning model", "matching_model": "Grocery matching model",
}


def _explain(error: ValidationError) -> str:
    """The first problem, in the page's own words."""
    first = error.errors()[0]
    where = []
    for part in first["loc"]:
        if isinstance(part, int):
            where[-1] += f" {part + 1}"
        else:
            where.append(LABELS.get(part, part))
    message = "can't be blank" if first["type"] == "string_too_short" else first["msg"]
    return f"{', '.join(where)}: {message}."


def load() -> Profile:
    """The saved answers, or blank ones. Never writes."""
    if not PROFILE_FILE.exists():
        return Profile()
    try:
        return Profile.model_validate_json(PROFILE_FILE.read_text(encoding="utf-8"))
    except ValidationError as e:
        raise MealAgentError(f"{PROFILE_FILE.name} isn't readable. {_explain(e)}") from e


def example() -> Profile:
    """Filled-in answers that show a new user how it's done."""
    return Profile.model_validate_json(EXAMPLE_FILE.read_text(encoding="utf-8"))


def check(answers) -> Profile:
    try:
        return Profile.model_validate(answers)
    except ValidationError as e:
        raise MealAgentError(_explain(e)) from e


def save(answers) -> Profile:
    profile = check(answers)
    write_json(PROFILE_FILE, profile.model_dump(mode="json"))
    return profile


# ---------------------------------------------------------------------------
# One order
# ---------------------------------------------------------------------------

def scale_count(count: int, factor: float) -> int:
    """Meals for this order; ui/app.js does the same sum to fill in its form."""
    return max(1, math.floor(count * factor + 0.5)) if count else 0


_AMOUNT_RE = re.compile(r"\s*(\d+(?:\.\d+)?)(\s*)(.*?)\s*")
_MEASURED = re.compile(r"(kg|l|lbs?|pounds?|lit(?:re|er)s?|gallons?)", re.I)


def scale_amount(amount: str, factor: float) -> str:
    """'2 gallons' for 7 days -> '1 gallon' for 3. Amounts it can't read stay."""
    found = _AMOUNT_RE.fullmatch(amount)
    if factor == 1 or not found:
        return amount
    value, space, unit = float(found[1]) * factor, found[2], found[3]
    if unit.lower() in ("g", "ml"):
        step = 10
    elif _MEASURED.fullmatch(unit):
        step = 0.5
    else:
        step = 1  # things you count
    value = max(step, math.floor(value / step + 0.5) * step)
    if value == 1 and unit.lower() in ("gallons", "litres", "liters", "pounds", "lbs"):
        unit = unit[:-1]
    return f"{value:g}{space}{unit}"


def make_brief(profile: Profile, days: int | None = None,
               counts: dict[str, int] | None = None, note: str = "") -> dict:
    """What this order asks for. `counts` overrides the scaled meal counts."""
    days = profile.days if days is None else days
    if type(days) is not int or not 1 <= days <= MAX_DAYS:
        raise MealAgentError(f"An order can last from 1 to {MAX_DAYS} days.")
    if not isinstance(note, str) or len(note) > 2000:
        raise MealAgentError("The note for this order is too long.")
    factor = days / profile.days
    counts = counts or {}
    unknown = set(counts) - {t.name for t in profile.meal_types}
    if unknown:
        raise MealAgentError("Your meal types have changed. Reload the page and try again.")

    meals = []
    for t in profile.meal_types:
        count = counts.get(t.name, scale_count(t.count, factor))
        if type(count) is not int or not 0 <= count <= MAX_MEALS:
            raise MealAgentError(f"The number of {t.name} must be from 0 to {MAX_MEALS}.")
        if count:
            meals.append({"type": t.name, "count": count, "servings": t.servings})
    if sum(m["count"] for m in meals) > MAX_MEALS:
        raise MealAgentError(f"That's more than {MAX_MEALS} meals. Try a shorter order.")
    if not meals and not profile.always_buy and not profile.snacks:
        raise MealAgentError("There's nothing to plan. Ask for at least one meal.")

    return {
        "days": days,
        "note": note.strip(),
        "meals": meals,
        "always_buy": [{"name": pantry.normalize(i.name), "amount": scale_amount(i.amount, factor)}
                       for i in profile.always_buy],
        "budget": round(profile.budget * factor) if profile.budget else None,
    }
