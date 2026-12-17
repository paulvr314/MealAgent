import json
import os
import sys
from datetime import datetime

import feedback
from conftest import read

PLAN = {
    "meals": [{"name": "Chili"}, {"name": "Tacos"}],
    "other_items": [{"name": "whole milk"}],
    "notes": " Planner notes. ",
}


def test_build_week_puts_date_first():
    week = feedback.build_week(PLAN, planned_on="2026-12-17")
    assert list(week) == ["planned_on", "meals", "other_items", "notes", "feedback"]
    assert week["meals"] == ["Chili", "Tacos"]
    assert week["notes"] == "Planner notes."


def test_build_week_without_date_has_no_date_key():
    assert "planned_on" not in feedback.build_week(PLAN)


def test_already_recorded_compares_last_week_meals():
    week = feedback.build_week(PLAN)
    assert not feedback.already_recorded({"weeks": []}, week)
    assert feedback.already_recorded({"weeks": [{"meals": ["Chili", "Tacos"]}]}, week)
    assert not feedback.already_recorded(
        {"weeks": [{"meals": ["Chili", "Tacos"]}, {"meals": ["Curry"]}]}, week)


def test_plan_date_is_file_modification_date(tmp_path):
    path = tmp_path / "meal_plan.json"
    path.write_text("{}", encoding="utf-8")
    stamp = datetime(2026, 10, 2, 21, 27).timestamp()
    os.utime(path, (stamp, stamp))
    assert feedback.plan_date(path) == "2026-10-02"


def test_main_appends_dated_week(tmp_path, monkeypatch):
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

    weeks = read(history_file)["weeks"]
    assert len(weeks) == 2
    assert weeks[-1]["planned_on"] == "2026-12-10"
    assert weeks[-1]["feedback"] == "Great week."
