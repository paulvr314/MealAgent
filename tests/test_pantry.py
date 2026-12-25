from types import SimpleNamespace

import pytest

import pantry
import pantry_snapshot
from conftest import read


# -- normalize / near matches ------------------------------------------------

def test_normalize_strips_lowercases_and_collapses_spaces():
    assert pantry.normalize("  Soy   Sauce ") == "soy sauce"


KEYS = ["frozen edamame", "sesame oil", "smoked paprika", "sweet paprika",
        "rice", "rice vinegar", "black pepper", "cayenne pepper", "butter",
        "peanut butter"]


@pytest.mark.parametrize("name, expected", [
    ("frozen shelled edamame", ["frozen edamame"]),
    ("Toasted Sesame Oil", ["sesame oil"]),
    ("paprika", ["smoked paprika", "sweet paprika"]),
    ("basmati rice", ["rice"]),
    ("pepper", ["black pepper", "cayenne pepper"]),
    ("unsalted butter", ["butter"]),
])
def test_near_matches_catch_drift(name, expected):
    assert pantry.find_near_matches(name, KEYS) == expected


@pytest.mark.parametrize("name", [
    "sesame oil",          # exact match is not drift
    "rice crackers",       # different head noun
    "red bell pepper",     # shares a head, but neither is a subset
    "cherry tomatoes",
    "microwave rice",      # its own product, not the staple
    "",
])
def test_near_matches_ignore_unrelated_names(name):
    assert pantry.find_near_matches(name, KEYS) == []


# -- mark_in_stock -----------------------------------------------------------

def test_mark_in_stock_updates_tracked_and_reports_untracked(pantry_file):
    updated, untracked = pantry.mark_in_stock(
        ["Sesame Oil", "sesame oil", "miso paste", "soy sauce"]
    )
    assert updated == ["sesame oil", "soy sauce"]
    assert untracked == ["miso paste"]
    saved = read(pantry_file)
    assert saved["sesame oil"]["status"] == "have"
    assert saved["soy sauce"]["status"] == "have"
    assert "miso paste" not in saved


def test_mark_in_stock_with_nothing_tracked_leaves_file_alone(pantry_file):
    before = pantry_file.read_text(encoding="utf-8")
    assert pantry.mark_in_stock(["miso paste"]) == ([], ["miso paste"])
    assert pantry_file.read_text(encoding="utf-8") == before


# -- CLI commands ------------------------------------------------------------

def _no_prompt(*_):
    raise AssertionError("must not prompt")


def test_stock_no_never_prompts_or_adds(pantry_file, monkeypatch):
    monkeypatch.setattr("builtins.input", _no_prompt)
    pantry.cmd_stock(SimpleNamespace(items=["sesame oil", "miso"], yes=False, no=True))
    saved = read(pantry_file)
    assert saved["sesame oil"]["status"] == "have"
    assert "miso" not in saved


def test_stock_yes_adds_unknown_as_uncategorized(pantry_file, monkeypatch):
    monkeypatch.setattr("builtins.input", _no_prompt)
    pantry.cmd_stock(SimpleNamespace(items=["Miso Paste"], yes=True, no=False))
    assert read(pantry_file)["miso paste"] == {"status": "have", "category": "uncategorized"}


def test_stock_interactive_declined_adds_nothing(pantry_file, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    pantry.cmd_stock(SimpleNamespace(items=["miso"], yes=False, no=False))
    assert "miso" not in read(pantry_file)


def test_out_marks_tracked_and_ignores_untracked(pantry_file):
    pantry.cmd_out(SimpleNamespace(items=["Olive Oil", "unicorn dust"]))
    saved = read(pantry_file)
    assert saved["olive oil"]["status"] == "out"
    assert "unicorn dust" not in saved


def test_add_rejects_existing_item(pantry_file):
    with pytest.raises(SystemExit) as exc:
        pantry.cmd_add(SimpleNamespace(item="Cumin", category=None))
    assert exc.value.code == 1


# -- snapshot ----------------------------------------------------------------

def test_snapshot_lists_both_halves_grouped_and_sorted(pantry_file):
    snapshot = pantry_snapshot.generate_snapshot()
    assert snapshot == {
        "in_stock": {
            "dry goods": ["rice"],
            "oils": ["olive oil"],
            "spices": ["cumin"],
        },
        "out_of_stock": {
            "frozen": ["frozen edamame"],
            "oils": ["sesame oil"],
            "sauces": ["soy sauce"],
        },
    }
    assert list(snapshot["in_stock"]) == sorted(snapshot["in_stock"])


def test_snapshot_main_writes_file(pantry_file):
    pantry_snapshot.main()
    assert read(pantry_snapshot.SNAPSHOT_FILE) == pantry_snapshot.generate_snapshot()
