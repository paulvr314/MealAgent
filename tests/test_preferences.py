"""The user's answers, and scaling them to one order."""

import pytest

import preferences
from errors import MealAgentError

PROFILE = preferences.Profile(days=7, budget=150, meal_types=[
    {"name": "Prep", "count": 2, "servings": 4}, {"name": "Never", "count": 0}],
    always_buy=[{"name": "Whole Milk", "amount": "2 gallons"}])


def test_answers_survive_saving(pantry_file):
    assert preferences.load() == preferences.Profile()
    assert not preferences.PROFILE_FILE.exists()            # reading never writes
    preferences.save(PROFILE.model_dump())
    assert preferences.load() == PROFILE


@pytest.mark.parametrize("change, message", [
    ({"days": None}, "Usual order length"),
    ({"budget": 0}, "Budget"),
    ({"meal_types": [{"name": " "}]}, "Meal types 1, Name: can't be blank."),
    ({"meal_types": [{"name": "A"}, {"name": "a "}]}, "same name"),
    ({"always_buy": [{"name": "milk", "amount": ""}]}, "Always buy 1, Amount: can't be blank."),
    ({"surprise": 1}, "surprise"),
])
def test_bad_answers_are_explained_and_not_saved(pantry_file, change, message):
    with pytest.raises(MealAgentError, match=message):
        preferences.save(PROFILE.model_dump() | change)
    assert not preferences.PROFILE_FILE.exists()


def test_damaged_file_is_reported(pantry_file):
    preferences.PROFILE_FILE.write_text("{", encoding="utf-8")
    with pytest.raises(MealAgentError, match="profile.json"):
        preferences.load()


@pytest.mark.parametrize("days, count, milk, budget", [
    (7, 2, "2 gallons", 150), (3, 1, "1 gallon", 64), (10, 3, "3 gallons", 214), (14, 4, "4 gallons", 300)])
def test_an_order_is_scaled_to_its_length(days, count, milk, budget):
    brief = preferences.make_brief(PROFILE, days)
    assert brief["meals"] == [{"type": "Prep", "count": count, "servings": 4}]
    assert brief["always_buy"] == [{"name": "whole milk", "amount": milk}]
    assert brief["budget"] == budget


@pytest.mark.parametrize("amount, factor, scaled", [
    ("500g", 1.5, "750g"), ("500 g", 0.1, "50 g"), ("8L", 0.5, "4L"), ("1kg", 0.1, "0.5kg"),
    ("12", 0.5, "6"), ("1 loaf", 0.2, "1 loaf"), ("3 bags", 1.5, "5 bags"),
    ("a few", 2, "a few"), ("2 x 4L", 2, "4 x 4L"), ("2.25 kg", 1, "2.25 kg")])
def test_scaling_amounts(amount, factor, scaled):
    assert preferences.scale_amount(amount, factor) == scaled


def test_counts_can_be_set_for_one_order():
    brief = preferences.make_brief(PROFILE, 3, {"Prep": 0, "Never": 2}, " hi ")
    assert brief["meals"] == [{"type": "Never", "count": 2, "servings": 2}] and brief["note"] == "hi"


def test_too_many_meals_is_refused():
    with pytest.raises(MealAgentError, match="more than"):
        preferences.make_brief(PROFILE, 7, {"Prep": 15, "Never": 10})


# ---- models ----

def test_models_default_and_never_cost_more_than_opus_5_6():
    profile = preferences.Profile()
    assert (profile.planning_model, profile.matching_model) == ("claude-opus-5-6", "claude-sonnet-5-6")
    assert all(cost_in <= 4 and cost_out <= 20 for _, cost_in, cost_out in preferences.MODELS.values())


@pytest.mark.parametrize("model, measured", [  # prompt_tests/2026-12-24.md, 7 days
    ("claude-opus-5-6", 0.172), ("claude-sonnet-5-6", 0.080),
    ("claude-sonnet-5-5", 0.135), ("claude-haiku-5-5", 0.009)])
def test_planning_estimates_match_the_measured_costs(model, measured):
    assert preferences.call_costs(model)["planning_cost"] == pytest.approx(measured, rel=0.05)


@pytest.mark.parametrize("field, label", [
    ("planning_model", "Meal planning model"), ("matching_model", "Grocery matching model")])
def test_a_model_not_on_the_list_is_refused(field, label):
    with pytest.raises(MealAgentError, match=label):
        preferences.save({field: "claude-fable-5-2"})
