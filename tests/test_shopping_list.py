import json

import pytest

import shopping_list as sl
from conftest import read


def item(name, quantity=None, is_staple=None):
    if is_staple is None:
        is_staple = quantity is None
    return {"name": name, "quantity": quantity, "is_staple": is_staple}


PLAN = {
    "meals": [
        {"name": "Chili", "estimated_calories": 1100, "servings": 4, "ingredients": [
            item("Ground Beef", "900g"),
            item("cumin"),                       # tracked, have  -> skipped
            item("olive oil"),
            item("soy sauce", "1 bottle", False), # tracked, out, wrongly flagged fresh
            item("frozen shelled edamame", "100g"),
            item("elbow macaroni"),              # staple, not a key -> untracked
            item("hummus", "200g"),
        ]},
        {"name": "Stir Fry", "estimated_calories": 900, "servings": 4, "ingredients": [
            item("ground beef", "500g"),
            item("sesame oil"),                  # tracked, out -> restock
            item("soy sauce"),
        ]},
    ],
    "other_items": [
        item("hummus", "1 tub (400g)"),
        {"name": "whole milk", "quantity": "2 gallons"},  # pre-2026-10-02: no is_staple
    ],
    "notes": "",
}


# -- quantities --------------------------------------------------------------

@pytest.mark.parametrize("a, b, expected", [
    ("400g", "200g", "600g"),
    ("1 gallon", "1 gallon", "2 gallon"),
    ("2 gallons", "1 gallons", "3 gallons"),
    ("1.5kg", "0.5kg", "2kg"),
    ("2", "3", "5"),
    ("2 cans (400g each)", "1 cans (400g each)", "3 cans (400g each)"),
    ("200g", "1 tub (400g)", "200g + 1 tub (400g)"),   # can't add: keep both
    ("a pinch", "200g", "a pinch + 200g"),
    (None, "200g", "200g"),
    ("200g", None, "200g"),
])
def test_combine_quantities(a, b, expected):
    assert sl.combine_quantities(a, b) == expected


# -- classification ----------------------------------------------------------

@pytest.fixture
def result(pantry_file):
    return sl.generate_shopping_list(PLAN)


def names(items):
    return [i.name for i in items]


def test_fresh_items_are_aggregated_with_sources(result):
    beef = next(i for i in result.fresh if i.name == "ground beef")
    assert beef.quantity == "1400g"
    assert beef.sources == ["Chili", "Stir Fry"]


def test_mismatched_units_are_kept_side_by_side(result):
    hummus = next(i for i in result.fresh if i.name == "hummus")
    assert hummus.quantity == "200g + 1 tub (400g)"


def test_pantry_key_wins_over_planner_flag(result):
    # soy sauce was flagged fresh in one meal; it's a pantry key, so restock.
    assert names(result.restock) == ["sesame oil", "soy sauce"]
    assert all(i.quantity is None for i in result.restock)


def test_in_stock_staples_are_skipped(result):
    assert result.skipped == ["cumin", "olive oil"]


def test_untracked_staple_is_separated(result):
    assert names(result.untracked) == ["elbow macaroni"]


def test_missing_is_staple_on_other_items_means_fresh(result):
    assert "whole milk" in names(result.fresh)


def test_fresh_drift_gets_near_match_hint(result):
    edamame = next(i for i in result.fresh if i.name == "frozen shelled edamame")
    assert edamame.near_matches == ["frozen edamame"]
    beef = next(i for i in result.fresh if i.name == "ground beef")
    assert beef.near_matches == []


def test_generation_does_not_touch_pantry(pantry_file):
    before = pantry_file.read_text(encoding="utf-8")
    sl.generate_shopping_list(PLAN)
    assert pantry_file.read_text(encoding="utf-8") == before


def test_formatted_list_shows_drift_hint(result):
    text = sl.format_shopping_list(result)
    assert "frozen shelled edamame — 100g   ⚠ pantry has 'frozen edamame'" in text
    assert "UNTRACKED STAPLES" in text


# -- confirm -----------------------------------------------------------------

@pytest.fixture
def saved_list(pantry_file, tmp_path):
    path = tmp_path / "shopping_list.json"
    path.write_text(json.dumps({
        "generated_at": "2026-12-17T10:00:00",
        "plan": "meal_plan.json",
        "confirmed_at": None,
        **sl.generate_shopping_list(PLAN).as_dict(),
    }), encoding="utf-8")
    return path


def test_confirm_restocks_and_records_time(pantry_file, saved_list, capsys):
    sl.confirm(saved_list)
    pantry = read(pantry_file)
    assert pantry["sesame oil"]["status"] == "have"
    assert pantry["soy sauce"]["status"] == "have"
    assert "elbow macaroni" not in pantry           # untracked: never auto-added
    assert pantry["frozen edamame"]["status"] == "out"  # drift: hinted, not acted on
    assert read(saved_list)["confirmed_at"]
    out = capsys.readouterr().out
    assert 'pantry.py stock "frozen edamame" --no' in out


def test_confirm_twice_is_a_noop(pantry_file, saved_list, capsys):
    sl.confirm(saved_list)
    pantry_file.write_text(pantry_file.read_text(encoding="utf-8").replace(
        '"have"', '"out"'), encoding="utf-8")
    sl.confirm(saved_list)
    assert read(pantry_file)["sesame oil"]["status"] == "out"
    assert "already confirmed" in capsys.readouterr().out


def test_confirm_without_saved_list_exits(tmp_path):
    with pytest.raises(SystemExit) as exc:
        sl.confirm(tmp_path / "missing.json")
    assert exc.value.code == 1
