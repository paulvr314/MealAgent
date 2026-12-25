"""app.py over real HTTP, against temp files and a fake planner client."""

import http.client
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

import app
import feedback
import meal_planner
import shopping_list
from conftest import read

PLAN = {
    "meals": [{"name": "Stir Fry", "meal_type": "Meals", "estimated_calories": 900, "servings": 2, "ingredients": [
        {"name": "beef", "quantity": "500g", "is_staple": False},
        {"name": "sesame oil", "quantity": None, "is_staple": True},
    ]}],
    "other_items": [],
    "notes": "n",
}


@pytest.fixture
def site(pantry_file, tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "MEAL_PLAN_FILE", tmp_path / "meal_plan.json")
    monkeypatch.setattr(feedback, "FEEDBACK_FILE", tmp_path / "feedback.json")
    monkeypatch.setattr(meal_planner, "BASE", tmp_path)
    monkeypatch.setattr(app.Generation, "running", False)
    monkeypatch.setattr(app.Generation, "error", None)
    monkeypatch.setattr(app.Matching, "running", False)
    monkeypatch.setattr(app.Matching, "error", None)
    (tmp_path / "meal_planner_prompt.md").write_text("prompt", encoding="utf-8")

    server = app.Server(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    port = server.server_address[1]

    def call(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {"Content-Type": "application/json"} | {
            k.replace("_", "-"): v for k, v in headers.items()}
        conn.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        is_json = res.getheader("Content-Type").startswith("application/json")
        return res.status, json.loads(raw) if is_json else raw.decode()

    yield SimpleNamespace(call=call, dir=tmp_path, port=port, pantry=pantry_file)
    server.shutdown()
    server.server_close()


def write_plan(site, plan=PLAN):
    (site.dir / "meal_plan.json").write_text(json.dumps(plan), encoding="utf-8")


def fake_api(monkeypatch, text, gate=None):
    def create(**kwargs):
        if gate:
            gate.wait(10)
        return SimpleNamespace(stop_reason="end_turn", stop_details=None,
                               content=[SimpleNamespace(type="text", text=text)])
    monkeypatch.setattr(meal_planner.anthropic, "Anthropic",
                        lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))


def wait_idle(site):
    for _ in range(200):
        state = site.call("GET", "/api/state")[1]
        if not state["generating"] and not state["matching"]:
            return state
        time.sleep(0.02)
    raise AssertionError("generation never finished")


@pytest.mark.parametrize("path", ["/", "/app.js", "/style.css"])
def test_serves_page_files(site, path):
    assert site.call("GET", path)[0] == 200


def test_unlisted_files_are_not_served(site):
    assert site.call("GET", "/../.env")[0] == 404
    assert site.call("GET", "/pantry.json")[0] == 404


def test_full_order_moves_through_every_step(site):
    assert site.call("GET", "/api/state")[1]["next"] == "plan"
    write_plan(site)
    assert site.call("GET", "/api/state")[1]["next"] == "shop"

    status, state = site.call("POST", "/api/list")
    assert (status, state["next"]) == (200, "confirm")
    assert [i["name"] for i in state["list"]["restock"]] == ["sesame oil"]
    assert state["pantry"]["sesame oil"]["status"] == "out"

    state = site.call("POST", "/api/confirm")[1]
    assert state["next"] == "feedback"
    assert state["pantry"]["sesame oil"]["status"] == "have"

    state = site.call("POST", "/api/feedback", {"text": " Good. "})[1]
    assert (state["next"], state["recorded"]) == ("plan", True)
    assert read(site.dir / "feedback.json")["orders"][0]["feedback"] == "Good."
    assert site.call("POST", "/api/feedback", {"text": "again"})[0] == 409


def test_reading_state_writes_nothing(site):
    write_plan(site)
    site.call("POST", "/api/list")
    site.call("POST", "/api/confirm")
    before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in site.dir.iterdir()}
    site.call("GET", "/api/state")
    assert before == {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in site.dir.iterdir()}


def test_confirmed_list_cannot_be_rebuilt(site):
    write_plan(site)
    site.call("POST", "/api/list")
    site.call("POST", "/api/confirm")
    assert site.call("POST", "/api/list")[0] == 409
    assert read(shopping_list.SHOPPING_LIST_FILE)["confirmed_at"]


def test_list_from_an_older_plan_is_ignored(site):
    write_plan(site)
    site.call("POST", "/api/list")
    later = time.time() + 60
    os.utime(site.dir / "meal_plan.json", (later, later))
    state = site.call("GET", "/api/state")[1]
    assert state["list"] is None and state["next"] == "shop"
    assert site.call("POST", "/api/confirm")[0] == 409


def test_generate_runs_in_background_and_blocks_other_writes(site, monkeypatch):
    gate = threading.Event()
    fake_api(monkeypatch, json.dumps(PLAN), gate)
    try:
        status, state = site.call("POST", "/api/plan")
        assert status == 200 and state["generating"]
        assert site.call("POST", "/api/plan")[0] == 409
        assert site.call("POST", "/api/list")[0] == 409
        assert site.call("POST", "/api/pantry/set", {"name": "cumin", "status": "out"})[0] == 200
    finally:
        gate.set()
    state = wait_idle(site)
    assert state["generation_error"] is None
    assert state["plan"]["meals"][0]["name"] == "Stir Fry"
    assert state["plan"]["order"]["days"] == 7
    assert "Meals: 1 planned, you asked for 3" in state["warnings"]


def test_unrecorded_plan_needs_force(site, monkeypatch):
    fake_api(monkeypatch, json.dumps({**PLAN, "notes": "new"}))
    write_plan(site)
    assert site.call("POST", "/api/plan")[0] == 409
    assert site.call("POST", "/api/plan", {"force": True})[0] == 200
    assert wait_idle(site)["plan"]["notes"] == "new"


def test_failed_generation_reports_error_and_keeps_old_plan(site, monkeypatch):
    fake_api(monkeypatch, '{"meals": []}')
    write_plan(site)
    site.call("POST", "/api/plan", {"force": True})
    state = wait_idle(site)
    assert "didn't match expected schema" in state["generation_error"]
    assert state["plan"] == PLAN


def test_pantry_add_set_remove(site):
    state = site.call("POST", "/api/pantry/add", {"name": " Miso  Paste ", "category": "sauces"})[1]
    assert state["pantry"]["miso paste"] == {"status": "have", "category": "sauces"}
    assert site.call("POST", "/api/pantry/add", {"name": "miso paste", "category": ""})[0] == 409
    state = site.call("POST", "/api/pantry/set", {"name": "miso paste", "status": "out"})[1]
    assert state["pantry"]["miso paste"]["status"] == "out"
    assert "miso paste" not in site.call("POST", "/api/pantry/remove", {"name": "miso paste"})[1]["pantry"]


@pytest.mark.parametrize("body", [{}, {"name": 3, "status": "have"},
                                  {"name": "cumin", "status": "maybe"},
                                  {"name": "nope", "status": "out"}])
def test_bad_pantry_input_is_rejected(site, body):
    assert site.call("POST", "/api/pantry/set", body)[0] == 409


def test_requests_from_other_sites_are_rejected(site):
    body = {"name": "cumin"}
    path = "/api/pantry/remove"
    assert site.call("POST", path, body, Origin="https://evil.example")[0] == 403
    assert site.call("POST", path, body, Host="evil.example")[0] == 403
    assert site.call("GET", "/api/state", Host="evil.example")[0] == 403
    assert site.call("POST", path, body, Content_Type="text/plain")[0] == 415
    assert "cumin" in read(site.pantry)
    assert site.call("POST", path, body, Origin=f"http://127.0.0.1:{site.port}")[0] == 200


# ---- ordering ----

BEEF = {"id": "111", "name": "Lean Ground Beef", "text": "$9.99 450 g", "price": 9.99, "available": True}
OIL = {"id": "222", "name": "Sesame Oil", "text": "$5.99 210 ml", "price": 5.99, "available": True}


def match_reply(**changes):
    beef = {"line": 0, "choice": 0, "sure": True, "unit": "g", "needed_amount": 500,
            "pack_amount": 450, "note": "", "better_search": None} | changes
    oil = {"line": 1, "choice": 0, "sure": True, "unit": "ml", "needed_amount": None,
           "pack_amount": 210, "note": "", "better_search": None}
    return json.dumps({"matches": [beef, oil]})


def start_order(site, monkeypatch, reply=None):
    write_plan(site)
    state = site.call("POST", "/api/list")[1]
    assert [s["query"] for s in state["searches"]] == ["beef", "sesame oil"]
    fake_api(monkeypatch, reply or match_reply())
    status, state = site.call("POST", "/api/order/match", {"results": [
        {"name": "beef", "query": "beef", "candidates": [BEEF]},
        {"name": "sesame oil", "query": "sesame oil", "candidates": [OIL]}]})
    assert status == 200 and state["matching"]
    return wait_idle(site)


def test_order_from_match_to_done(site, monkeypatch):
    state = start_order(site, monkeypatch)
    beef = state["order"]["lines"][0]
    assert (beef["choice"], beef["count"], beef["include"]) == ("111", 1, True)

    state = site.call("POST", "/api/order/line", {"name": "beef", "count": 2})[1]
    assert state["order"]["lines"][0]["count"] == 2
    site.call("POST", "/api/order/result", {"name": "beef", "status": "added", "message": "1 in the cart"})
    state = site.call("POST", "/api/order/done")[1]
    assert state["order"]["filled_at"]
    assert read(site.dir / "product_map.json")["beef"]["id"] == "111"
    # Filling a cart is not buying: the pantry waits for confirm.
    assert state["pantry"]["sesame oil"]["status"] == "out" and state["next"] == "confirm"


def test_failed_matching_is_reported(site, monkeypatch):
    state = start_order(site, monkeypatch, reply="not json")
    assert "weren't readable" in state["matching_error"] and state["order"] is None


def test_rebuilding_the_list_drops_the_old_order(site, monkeypatch):
    start_order(site, monkeypatch)
    path = shopping_list.SHOPPING_LIST_FILE
    path.write_text(json.dumps({**read(path), "generated_at": "2099-01-01T00:00:00"}), encoding="utf-8")
    assert site.call("GET", "/api/state")[1]["order"] is None
    assert site.call("POST", "/api/order/done")[0] == 409


def test_confirmed_list_cannot_be_ordered(site, monkeypatch):
    start_order(site, monkeypatch)
    site.call("POST", "/api/confirm")
    assert site.call("POST", "/api/order/match", {"results": [{"name": "beef"}]})[0] == 409


@pytest.mark.parametrize("body", [
    {"name": "beef", "count": 0}, {"name": "beef", "count": 99}, {"name": "beef", "count": True},
    {"name": "beef", "choice": "999"}, {"name": "tofu", "count": 1}])
def test_bad_order_edits_are_rejected(site, monkeypatch, body):
    start_order(site, monkeypatch)
    assert site.call("POST", "/api/order/line", body)[0] == 409


def test_changes_after_filling_become_update_steps(site, monkeypatch):
    start_order(site, monkeypatch)
    todo = lambda state: [[(s["id"], s["count"]) for s in l["todo"]] for l in state["order"]["lines"]]
    site.call("POST", "/api/order/cleared", {"removed": ["Old soup"]})
    for name in ("beef", "sesame oil"):
        state = site.call("POST", "/api/order/result", {"name": name, "status": "added"})[1]
    assert todo(state) == [[], []] and state["order"]["removed"] == ["Old soup"]

    site.call("POST", "/api/order/line", {"name": "beef", "count": 3})
    state = site.call("POST", "/api/order/line", {"name": "sesame oil", "include": False})[1]
    assert todo(state) == [[("111", 3)], [("222", 0)]]
    state = site.call("POST", "/api/order/result", {"name": "sesame oil", "status": "removed"})[1]
    assert todo(state) == [[("111", 3)], []]

    state = site.call("POST", "/api/order/restart")[1]
    assert state["order"]["cleared_at"] is None and todo(state) == [[("111", 3)], []]


# ---- preferences and the order form ----

def test_preferences_are_saved_and_reported(site):
    state = site.call("GET", "/api/state")[1]
    assert state["profile"]["days"] == 7 and state["profile_saved"] is False
    profile = state["profile"] | {"days": 10, "restrictions": " no peanuts "}
    status, state = site.call("POST", "/api/preferences", {"profile": profile})
    assert status == 200 and state["profile_saved"]
    assert (state["profile"]["days"], state["profile"]["restrictions"]) == (10, "no peanuts")
    status, answer = site.call("POST", "/api/preferences", {"profile": profile | {"days": 0}})
    assert status == 409 and answer["error"].startswith("Usual order length")
    assert read(site.dir / "profile.json")["days"] == 10
    assert site.call("POST", "/api/preferences", {})[0] == 409


def test_the_order_form_reaches_the_plan(site, monkeypatch):
    fake_api(monkeypatch, json.dumps(PLAN))
    body = {"days": 3, "counts": {"Meals": 1}, "note": " no fish "}
    assert site.call("POST", "/api/plan", body)[0] == 200
    state = wait_idle(site)
    assert state["generation_error"] is None
    brief = state["plan"]["order"]
    assert (brief["days"], brief["note"]) == (3, "no fish")
    assert brief["meals"] == [{"type": "Meals", "count": 1, "servings": 2}]
    assert state["warnings"] == []
    state = site.call("POST", "/api/feedback", {"text": "ok"})[1]
    assert state["orders"][0]["days"] == 3


@pytest.mark.parametrize("body", [
    {"days": 0}, {"days": "7"}, {"days": 99}, {"counts": [1]}, {"counts": {"Nope": 1}},
    {"counts": {"Meals": -1}}, {"counts": {"Meals": 0}}, {"note": 5}])
def test_bad_order_forms_never_reach_claude(site, body):
    assert site.call("POST", "/api/plan", body)[0] == 409
    assert not site.call("GET", "/api/state")[1]["generating"]
