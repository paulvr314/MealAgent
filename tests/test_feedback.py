import json
import os
import sys
from datetime import date, datetime

import feedback
from conftest import read

PLAN = {
    "meals": [{"name": "Chili"}, {"name": "Tacos"}],
    "other_items": [{"name": "whole milk"}],
    "notes": " Planner notes. ",
}


def test_entry_puts_date_first():
    entry = feedback.build_entry(PLAN, planned_on="2026-12-17")
    assert list(entry) == ["planned_on", "days", "meals", "other_items", "notes", "feedback"]
    assert entry["meals"] == ["Chili", "Tacos"]
    assert entry["notes"] == "Planner notes."


def test_entry_without_date_has_no_date_key():
    assert "planned_on" not in feedback.build_entry(PLAN)


def test_already_recorded_compares_last_order_meals():
    entry = feedback.build_entry(PLAN)
    assert not feedback.already_recorded({"orders": []}, entry)
    assert feedback.already_recorded({"orders": [{"meals": ["Chili", "Tacos"]}]}, entry)
    assert not feedback.already_recorded(
        {"orders": [{"meals": ["Chili", "Tacos"]}, {"meals": ["Curry"]}]}, entry)


def test_plan_date_is_file_modification_date(tmp_path):
    path = tmp_path / "meal_plan.json"
    path.write_text("{}", encoding="utf-8")
    stamp = datetime(2026, 10, 2, 21, 27).timestamp()
    os.utime(path, (stamp, stamp))
    assert feedback.plan_date(path) == "2026-10-02"


def test_main_appends_dated_order_to_an_old_file(tmp_path, monkeypatch):
    plan_file = tmp_path / "meal_plan.json"
    plan_file.write_text(json.dumps(PLAN), encoding="utf-8")
    stamp = datetime(2026, 12, 10, 9, 0).timestamp()
    os.utime(plan_file, (stamp, stamp))
    history_file = tmp_path / "feedback.json"
    history_file.write_text(json.dumps({"weeks": [{"meals": ["Old"]}]}), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "feedback.py", "--meal-plan", str(plan_file),
        "--feedback-file", str(history_file), "--feedback", " Great week. ",
    ])
    feedback.main()

    orders = read(history_file)["orders"]
    assert len(orders) == 2
    assert orders[-1]["planned_on"] == "2026-12-10"
    assert orders[-1]["feedback"] == "Great week."
    assert orders[0] == {"meals": ["Old"], "days": 7}     # from before orders replaced weeks
    assert "weeks" not in read(history_file)


def test_entry_keeps_the_length_of_the_order():
    assert feedback.build_entry(PLAN | {"order": {"days": 10}})["days"] == 10


def test_past_orders_get_ages_and_repeat_rules():
    def past(planned_on=None, days=7):
        return {"meals": ["x"], "days": days} | ({"planned_on": planned_on} if planned_on else {})
    history = {"orders": [past(), past("2026-10-29"), past("2026-10-30"), past("2026-12-03", 21),
                          past("2026-12-09"), past("2026-12-10"), past("2026-12-24")]}
    out = feedback.past_orders(history, date(2026, 12, 24))
    assert [(o["age"], o["rule"]) for o in out] == [
        (0, "do not repeat"), (14, "do not repeat"),
        (15, "repeat only if the feedback loved it"),
        (21, "do not repeat"),                              # a 21-day order, just eaten
        (55, "repeat only if the feedback loved it"), (56, "repeat only if the feedback loved it"),
        (56, "repeat only if the feedback loved it")]       # undated: at least as old
    assert [o["dated"] for o in out][-2:] == [True, False]
    assert feedback.repeat_rule(57, 7) == "free to repeat"
    unknown = feedback.past_orders({"orders": [past()]}, date(2026, 12, 24))[0]
    assert unknown["age"] is None and "unknown" in unknown["rule"]
