import json
from datetime import date
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import meal_planner as mp
from errors import MealAgentError


def fresh(name, quantity="1"):
    return {"name": name, "quantity": quantity, "is_staple": False}


def staple(name):
    return {"name": name, "quantity": None, "is_staple": True}


def make_plan(ingredients, other_items=(), n_meals=mp.EXPECTED_MEALS):
    meals = [{"name": f"Meal {i}", "estimated_calories": 1000, "servings": 4,
              "ingredients": ingredients if i == 0 else []} for i in range(n_meals)]
    return mp.MealPlan.model_validate(
        {"meals": meals, "other_items": list(other_items), "notes": "n"})


# -- schema ------------------------------------------------------------------

def test_schema_makes_is_staple_a_const_union():
    schema = json.dumps(mp.build_output_format()["schema"])
    assert '"const": true' in schema and '"const": false' in schema
    assert '"additionalProperties": false' in schema


def test_staple_with_quantity_is_rejected():
    with pytest.raises(ValidationError):
        make_plan([{"name": "cumin", "quantity": "1 tsp", "is_staple": True}])


@pytest.mark.parametrize("quantity", [None, "", "   "])
def test_fresh_without_quantity_is_rejected(quantity):
    with pytest.raises(ValidationError):
        make_plan([{"name": "beef", "quantity": quantity, "is_staple": False}])


def test_extra_keys_are_rejected():
    with pytest.raises(ValidationError):
        make_plan([{**fresh("beef"), "brand": "x"}])


# -- warnings ----------------------------------------------------------------

def test_warnings_flag_drift_and_meal_count(pantry_file, capsys):
    plan = make_plan(
        [fresh("frozen shelled edamame", "100g"), staple("elbow macaroni"),
         staple("toasted sesame oil"), staple("cumin"), fresh("beef", "500g")],
        n_meals=3,
    )
    mp.warn_on_plan_issues(plan)
    out = capsys.readouterr().out
    assert "3 meals planned, expected 4" in out
    assert "'frozen shelled edamame' in Meal 0: fresh, but close to a staple — pantry has 'frozen edamame'" in out
    assert "'elbow macaroni' in Meal 0: staple isn't a pantry key\n" in out
    assert "'toasted sesame oil' in Meal 0: staple isn't a pantry key — pantry has 'sesame oil'" in out
    assert "cumin" not in out and "beef" not in out


def test_clean_plan_has_no_warnings(pantry_file, capsys):
    mp.warn_on_plan_issues(make_plan([staple("Cumin"), fresh("beef", "500g")]))
    assert capsys.readouterr().out == ""


# -- user message ------------------------------------------------------------

def test_user_message_leads_with_date_and_includes_inputs(tmp_path, monkeypatch):
    (tmp_path / "preferences.md").write_text("I like chili.", encoding="utf-8")
    (tmp_path / "pantry_snapshot.json").write_text(
        json.dumps({"in_stock": {}, "out_of_stock": {"oils": ["sesame oil"]}}),
        encoding="utf-8")
    monkeypatch.setattr(mp, "BASE", tmp_path)

    message = mp.build_user_message(today=date(2026, 12, 17))

    assert message.startswith("## Today's date\n\n2026-12-17")
    assert "I like chili." in message
    assert '"sesame oil"' in message
    assert "No feedback history yet." in message
    assert message.endswith("Generate this week's meal plan now.")


# -- response handling -------------------------------------------------------

def response(stop_reason, *blocks):
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks), stop_details=None)


def test_extract_skips_thinking_blocks():
    r = response("end_turn",
                 SimpleNamespace(type="thinking", thinking="..."),
                 SimpleNamespace(type="text", text='{"a": 1}'))
    assert mp.extract_plan_text(r) == '{"a": 1}'


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_extract_raises_on_unusable_stop(stop_reason):
    with pytest.raises(MealAgentError):
        mp.extract_plan_text(response(stop_reason, SimpleNamespace(type="text", text="{")))
