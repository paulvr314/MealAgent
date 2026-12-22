"""Matching search results to list lines, with a fake Claude client."""

import json
from types import SimpleNamespace

import pytest

import order
from conftest import read
from errors import MealAgentError

LIST = {"generated_at": "2026-12-22T10:00:00", "restock": [], "untracked": [],
        "fresh": [{"name": "Black Beans", "quantity": "800g"}]}


def product(id, name="Black Beans", available=True):
    return {"id": id, "name": name, "text": f"{name} 398 ml $1.99", "price": 1.99, "available": available}


def client(calls=None, **answer):
    answer = {"line": 0, "choice": 0, "sure": True, "unit": "g", "needed_amount": 800,
              "pack_amount": 398, "note": "", "better_search": None} | answer

    def create(**kwargs):
        if calls is not None:
            calls.append(kwargs["messages"][0]["content"])
        return SimpleNamespace(stop_reason="end_turn", stop_details=None, content=[
            SimpleNamespace(type="text", text=json.dumps({"matches": [answer]}))])
    return SimpleNamespace(messages=SimpleNamespace(create=create))


def build(candidates, api):
    return order.build_lines(
        LIST, [{"name": "Black Beans", "query": "black beans", "candidates": candidates}], api)[0]


@pytest.mark.parametrize("needed, pack, count", [
    (800, 398, 2),       # 4 g short is fine
    (800, 450, 2),
    (250, 900, 1),
    (7600, 4000, 2),     # 2 gallons of milk
    (4, 12, 1),
    (500, 200, 3),
    (None, 398, None), (800, None, None), (800, 0, None),
])
def test_pack_count(needed, pack, count):
    assert order.pack_count(needed, pack) == count


def test_line_gets_product_and_count(pantry_file):
    line = build([product("1"), product("2")], client(choice=1))
    assert (line["choice"], line["count"], line["sure"], line["include"]) == ("2", 2, True, True)


def test_unknown_pack_size_needs_a_check(pantry_file):
    line = build([product("1")], client(pack_amount=None))
    assert (line["count"], line["sure"]) == (1, False)
    assert "Pack size unknown" in line["note"]


def test_no_match_is_left_out(pantry_file):
    line = build([product("1", "Jelly Beans")], client(choice=None, better_search="canned black beans"))
    assert (line["choice"], line["include"]) == (None, False)
    assert line["better_search"] == "canned black beans"


def test_out_of_range_choice_is_not_trusted(pantry_file):
    assert build([product("1")], client(choice=7))["choice"] is None


def test_nothing_found_asks_once_for_a_better_search(pantry_file):
    calls = []
    api = client(calls, choice=None, better_search="beans")
    lines = order.build_lines(LIST, [{"name": "Black Beans", "query": "Black Beans", "candidates": []}], api)
    assert (lines[0]["choice"], lines[0]["better_search"]) == (None, "beans")
    lines = order.build_lines(LIST, [{"name": "Black Beans", "query": "beans", "candidates": []}], api)
    assert lines[0]["include"] is False and len(calls) == 1


def test_last_times_product_is_reused_while_available(pantry_file):
    order.PRODUCT_MAP_FILE.write_text(json.dumps(
        {"black beans": {"id": "2", "product": "x", "query": "beans"}}), encoding="utf-8")
    assert order.searches(LIST)[0]["query"] == "beans"
    calls = []
    line = build([product("1", "Other"), product("2")], client(calls))
    assert line["choice"] == "2" and "Other" not in calls[0]
    assert len(line["candidates"]) == 2            # still swappable
    line = build([product("1", "Other"), product("2", available=False)], client(calls))
    assert line["choice"] == "1"


def test_untrusted_search_results_are_cleaned(pantry_file):
    line = build([{"id": "javascript:1"}, "junk", {**product("5"), "name": "x" * 999, "extra": 1}], client())
    assert [c["id"] for c in line["candidates"]] == ["5"]
    assert len(line["candidates"][0]["name"]) == 150 and "extra" not in line["candidates"][0]
    with pytest.raises(MealAgentError):
        order.build_lines(LIST, [{"name": "not on the list"}], client())


def test_second_search_merges_into_the_order(pantry_file):
    lines = [dict(name=n, choice=None) for n in ("a", "b")]
    order.save_lines(LIST, lines)
    order.save_lines(LIST, [dict(name="b", choice="9")])
    assert [l["choice"] for l in read(order.ORDER_FILE)["lines"]] == [None, "9"]
