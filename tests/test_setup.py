"""First run: the welcome page, the API key, quitting and where data lives."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest

import api_key
import app
import pantry
import preferences
from conftest import read
from errors import MealAgentError
from test_app import site  # noqa: F401  (fixture)

ROOT = Path(__file__).parent.parent
KEY = "sk-ant-api03-abcdefghijklmnop"


def fake_models(monkeypatch, error=None):
    def make(**kwargs):
        def list_models(limit):
            if error:
                raise error
        return SimpleNamespace(models=SimpleNamespace(list=list_models))
    monkeypatch.setattr(api_key.anthropic, "Anthropic", make)


def test_the_example_is_valid_and_holds_nothing_risky_by_default():
    example = preferences.example()
    # "Always buy" items skip Claude, so they'd ignore a new user's allergies.
    assert example.always_buy == []
    assert example.restrictions == ""
    text = example.model_dump_json().lower()
    assert not [w for w in ("peanut", "cashew", "shrimp", "office", "1.94", "kg") if w in text]


def test_common_staples_are_normalised_unique_and_categorised():
    staples = pantry.common_staples()
    names = [n for group in staples.values() for n in group]
    assert set(staples) <= pantry.KNOWN_CATEGORIES
    assert len(names) == len(set(names)) and names == [pantry.normalize(n) for n in names]


def test_setup_saves_answers_and_pantry_once(site):  # noqa: F811
    site.pantry.unlink()
    profile = site.call("GET", "/api/state")[1]["example"] | {"restrictions": "no fish"}
    body = {"profile": profile, "in_stock": ["rice", "not a staple"]}
    status, state = site.call("POST", "/api/setup", body)
    assert status == 200 and state["profile_saved"]
    assert state["profile"]["restrictions"] == "no fish"
    assert [n for n, i in state["pantry"].items() if i["status"] == "have"] == ["rice"]
    assert state["pantry"]["cumin"] == {"status": "out", "category": "spices"}
    assert site.call("POST", "/api/setup", body)[0] == 409


def test_setup_keeps_an_existing_pantry(site):  # noqa: F811
    before = read(site.pantry)
    profile = preferences.example().model_dump(mode="json")
    assert site.call("POST", "/api/setup", {"profile": profile, "in_stock": []})[0] == 200
    assert read(site.pantry) == before


@pytest.mark.parametrize("body", [
    {"profile": {"days": 0}, "in_stock": []}, {"profile": {}, "in_stock": "rice"}, {}])
def test_bad_setup_writes_nothing(site, body):  # noqa: F811
    site.pantry.unlink()
    assert site.call("POST", "/api/setup", body)[0] == 409
    assert not site.pantry.exists() and not (site.dir / "profile.json").exists()


def test_a_good_key_is_saved_and_never_sent_back(site, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    fake_models(monkeypatch)
    assert site.call("GET", "/api/state")[1]["has_key"] is False
    status, state = site.call("POST", "/api/key", {"key": f"  {KEY}\n"})
    assert status == 200 and state["has_key"] is True
    assert KEY not in json.dumps(state)
    assert KEY in (site.dir / ".env").read_text(encoding="utf-8")
    assert os.environ["ANTHROPIC_API_KEY"] == KEY


@pytest.mark.parametrize("key", [None, "", "hello", "sk-ant-abcdefghijklm\nX=1"])
def test_malformed_keys_never_reach_claude(site, monkeypatch, key):  # noqa: F811
    monkeypatch.setattr(api_key.anthropic, "Anthropic", lambda **k: pytest.fail("called"))
    assert site.call("POST", "/api/key", {"key": key})[0] == 409
    assert not (site.dir / ".env").exists()


def test_a_rejected_key_is_not_saved(site, monkeypatch):  # noqa: F811
    reply = SimpleNamespace(request=None, status_code=401, headers={})
    fake_models(monkeypatch, anthropic.AuthenticationError("no", response=reply, body=None))
    status, answer = site.call("POST", "/api/key", {"key": KEY})
    assert status == 409 and "didn't accept" in answer["error"]
    assert not (site.dir / ".env").exists()


def test_planning_without_a_key_says_what_to_do(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(MealAgentError, match="Preferences"):
        api_key.client()


def test_quit_stops_the_server_unless_a_paid_call_is_running(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app.Generation, "running", True)
    assert site.call("POST", "/api/quit")[0] == 409
    assert app._already_running(f"http://127.0.0.1:{site.port}")
    monkeypatch.setattr(app.Generation, "running", False)
    stopped = []
    monkeypatch.setattr(app.Server, "shutdown", lambda self: stopped.append(1))
    assert site.call("POST", "/api/quit")[0] == 200
    for _ in range(100):
        if stopped:
            break
        time.sleep(0.01)
    monkeypatch.undo()  # the fixture needs the real shutdown
    assert stopped


def test_data_folder_can_be_moved(tmp_path):
    code = ("import paths, pantry, feedback, order, preferences, shopping_list, pantry_snapshot, meal_planner as m;"
            "print(*{p.parent for p in (pantry.PANTRY_FILE, feedback.FEEDBACK_FILE, order.ORDER_FILE,"
            " preferences.PROFILE_FILE, shopping_list.SHOPPING_LIST_FILE, pantry_snapshot.SNAPSHOT_FILE,"
            " m.BASE / 'x', paths.ENV_FILE)}); assert m.read_text('meal_planner_prompt.md')")
    folder = tmp_path / "data"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         check=True, env=os.environ | {"MEALAGENT_DATA": str(folder)}).stdout
    assert out.strip() == str(folder)


def test_personal_files_are_not_in_git():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
    if tracked.returncode:
        pytest.skip("not a git checkout")
    assert not {"profile.json", "pantry.json", "feedback.json", "product_map.json", ".env"} & set(tracked.stdout.split())
