"""Matching search results to list lines, with a fake Claude client."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import order
import preferences
import shopping_list
from conftest import fake_client, read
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
    return fake_client(create)


def build(candidates, api):
    return order.build_lines(
        LIST, [{"name": "Black Beans", "query": "black beans", "candidates": candidates}], api)[0]


@pytest.mark.parametrize("needed, pack, count", [
    (800, 398, 2),       # 4 g short is fine
    (800, 450, 2),
    (250, 900, 1),
    (7600, 4000, 2),     # 2 gallons of milk
    (4, 12, 1),
    (500, 200, 3),       # half a pack over rounds up
    (1500, 1060, 1),     # 29% short
    (1000, 454, 2),      # 9% short, not 3 packs
    (400, 227, 2),
    (360, 250, 2),       # 1 would be 31% short
    (1000, 700, 1),      # exactly 30% short
    (100, 1000, 1),
    (None, 398, None), (800, None, None), (800, 0, None),
])
def test_pack_count(needed, pack, count):
    assert order.pack_count(needed, pack) == count


@pytest.mark.parametrize("needed, pack, count", [(1500, 1060, 2), (7571, 4000, 2), (2400, 1000, 3), (1050, 1000, 1)])
def test_always_buy_amounts_are_kept_closely(needed, pack, count):
    assert order.pack_count(needed, pack, order.MAX_SHORT_EXACT) == count


def test_always_buy_is_carried_from_the_plan_to_the_line(pantry_file):
    plan = {"order": {"always_buy": [{"name": "Whole  Milk"}]}, "meals": [],
            "other_items": [{"name": n, "quantity": "1500g"} for n in ("whole milk", "yoghurt")]}
    made = {"generated_at": "x"} | shopping_list.generate_shopping_list(plan).as_dict()
    api = lambda n: client(line=n, needed_amount=1500, pack_amount=1060)
    results = [{"name": n, "query": n, "candidates": [product("1")]} for n in ("whole milk", "yoghurt")]
    assert order.build_lines(made, results, api(0))[0]["count"] == 2
    assert order.build_lines(made, results, api(1))[1]["count"] == 1


def test_rounding_down_and_cost_are_shown(pantry_file):
    order.save_lines(LIST, [build([product("1"), product("2")], client(needed_amount=1500, pack_amount=1060))])
    shown = lambda: [(l["short"], l["cost"]) for l in order.view(LIST)["lines"]][0]
    assert shown() == ("1.06 kg for 1.5 kg", 1.99)
    order.edit_line(LIST, {"name": "Black Beans", "count": 2})
    assert shown() == (None, 3.98)
    order.edit_line(LIST, {"name": "Black Beans", "choice": "2"})
    order.edit_line(LIST, {"name": "Black Beans", "count": 1})
    assert shown() == (None, 1.99)              # the other product's pack size isn't known


def test_a_few_grams_short_is_not_worth_mentioning(pantry_file):
    assert order.rounded_down(build([product("1")], client())) is None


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
    two = {**LIST, "fresh": [{"name": n, "quantity": "1"} for n in ("a", "b")]}
    order.save_lines(two, [dict(name=n, choice=None, candidates=[]) for n in ("a", "b")])
    order.save_lines(two, [dict(name="b", choice="9", candidates=[])])
    assert [l["choice"] for l in read(order.ORDER_FILE)["lines"]] == [None, "9"]


@pytest.mark.parametrize("name, grams", [
    ("Beans - Green, Whole, Fresh, 1 Pound", 454), ("Cashews - Roasted, Bulk, 100 Gram", 100),
    ("Chicken Thighs, Family Pack, 1.13 Kilogram", 1130), ("Black Beans, 398 Millilitre", None),
    ("Lemons - Large, Fresh, 1 Each", None),
])
def test_product_grams(name, grams):
    assert order.product_grams(name) == grams


def line(placed, include=True, choice="1", count=2):
    return {"placed": placed, "include": include, "choice": choice, "count": count,
            "candidates": [product("1"), product("2", "Green Beans, 1 Pound")]}


@pytest.mark.parametrize("line, steps", [
    (line(None), [("1", 2)]),                                       # not added yet
    (line({"id": "1", "count": 2}), []),                            # as wanted
    (line({"id": "1", "count": 3}), [("1", 2)]),                    # count changed
    (line({"id": "1", "count": 2}, include=False), [("1", 0)]),     # unticked
    (line({"id": "2", "count": 2}), [("2", 0), ("1", 2)]),          # swapped
    (line({"id": "1", "count": None}), [("1", 2)]),                 # partly added
    (line(None, include=False), []),
    (line(None, include=False, choice=None), []),
])
def test_update_steps(line, steps):
    assert [(s["id"], s["count"]) for s in order.line_todo(line)] == steps


def test_weight_is_passed_for_items_sold_by_the_gram():
    assert order.line_todo(line(None, choice="2"))[0]["grams"] == 908


def test_orders_from_before_tracking_are_understood(pantry_file):
    def old(name, status, message, **extra):
        result = {"status": status, "message": message}
        return {**line(None), "name": name, "result": result, **extra}
    lines = [old("chicken", "added", "2 already in your list", count=1),
             old("paprika", "added", "1 in your list", include=False),
             old("beans", "failed", "")]
    for l in lines:
        del l["placed"]
    order.ORDER_FILE.write_text(json.dumps({"list": LIST["generated_at"], "lines": lines}), encoding="utf-8")
    todo = [[(s["id"], s["count"]) for s in l["todo"]] for l in order.view(LIST)["lines"]]
    assert todo == [[("1", 1)], [("1", 0)], [("1", 2)]]


def test_a_new_search_starts_a_new_order(pantry_file):
    order.save_lines(LIST, [dict(name="Black Beans", choice=None, candidates=[])])
    order.record_cleared(LIST, {"removed": ["Old soup"]})
    order.finish(LIST)
    order.save_lines(LIST, [dict(name="Black Beans", choice=None, candidates=[])])
    saved = read(order.ORDER_FILE)
    assert saved["cleared_at"] is None and saved["filled_at"] is None


def test_page_and_extension_versions_match():
    """The page refuses to work with any other version of the extension."""
    root = Path(order.__file__).parent
    version = json.loads((root / "extension/manifest.json").read_text(encoding="utf-8"))["version"]
    assert f'EXTENSION_VERSION = "{version}"' in (root / "ui/app.js").read_text(encoding="utf-8")


# ---- sold by weight ----

def bulk(id="406", name="Cashews - Roasted, Bulk, 100 Gram", price="$2.69/100g"):
    return {"id": id, "name": name, "text": f"{name}, {price} Plain. was $4.69/100g", "price": None, "available": True}


@pytest.mark.parametrize("text, answer", [
    ("Cashews - Roasted, Bulk, 100 Gram, $2.69/100g Plain roasted", True),
    ("Beans - Green, 1 Pound, $3.99/lb", True), ("Salmon, $29.90 / kg", True),
    ("Ground Beef, Fresh, 454 Gram, $9.00 Regular $9.00 $1.98/100g", False),
    ("Potatoes - Russet Potatoes Bulk, 320 Gram, $2.11 avg/ea Sold in Singles", False),
    ("No price", False),
])
def test_sold_by_weight(text, answer):
    assert order.sold_by_weight({"text": text}) is answer


@pytest.mark.parametrize("product, answer, grams", [
    (bulk(), dict(needed_amount=500, pack_amount=100), 500),
    (bulk(), dict(needed_amount=2500, pack_amount=100), 2500),    # more than 20 packs
    (bulk(name="Beans - Green, 1 Pound", price="$3.99/lb"), dict(needed_amount=300, pack_amount=454), 300),
    (bulk(name="Peppers, 200 Gram", price="$4.99/lb"), dict(needed_amount=3, pack_amount=None, unit="each"), 600),
    (bulk(name="Peppers", price="$4.99/lb"), dict(needed_amount=3, pack_amount=None, unit="each"), None),
])
def test_weight_is_ordered_in_grams(pantry_file, product, answer, grams):
    line = build([product], client(**answer))
    assert line["grams"] == grams and order.line_todo(line)[0]["grams"] == grams
    assert line["sure"] is (answer.get("unit") != "each")


def test_editing_grams(pantry_file):
    order.save_lines(LIST, [build([bulk(), product("2")], client(needed_amount=500, pack_amount=100))])
    todo = lambda: order.view(LIST)["lines"][0]["todo"]
    order.record_result(LIST, {"name": "Black Beans", "status": "partial"})
    assert todo() == [{"id": "406", "count": 5, "grams": 500}]    # still to do
    order.record_result(LIST, {"name": "Black Beans", "status": "added"})
    assert todo() == []
    order.edit_line(LIST, {"name": "Black Beans", "grams": 750})
    assert [s["grams"] for s in todo()] == [750]
    for bad in (0, 10_001, 1.5, "5", True):
        with pytest.raises(MealAgentError):
            order.edit_line(LIST, {"name": "Black Beans", "grams": bad})


def test_orders_saved_as_packs_get_grams(pantry_file):
    old = build([bulk()], client(needed_amount=500, pack_amount=100))
    del old["grams"]
    order.save_lines(LIST, [old])
    assert order.view(LIST)["lines"][0]["todo"][0]["grams"] == 500


def test_bulk_cost_and_remembered_price(pantry_file):
    order.save_lines(LIST, [build([bulk()], client(needed_amount=500, pack_amount=100))])
    assert order.view(LIST)["lines"][0]["cost"] == 13.45
    order.record_result(LIST, {"name": "Black Beans", "status": "added"})
    assert order.known_products()["black beans"]["price"] == "$2.69/100g"


@pytest.mark.parametrize("price, cost", [("$9.99/lb", 11.01), ("$29.90 / kg", 14.95)])
def test_cost_per_pound_and_kilogram(pantry_file, price, cost):
    line = build([bulk(price=price)], client(needed_amount=500, pack_amount=None))
    assert order.line_cost(line) == cost


# ---- restrictions ----

def test_restrictions_reach_the_matcher(pantry_file):
    calls = []
    build([product("1")], client(calls))
    assert "restrictions" not in calls[0]
    preferences.save({"restrictions": "peanut\n\nallergy"})
    build([product("1")], client(calls))
    assert calls[1].startswith("The household's allergies and restrictions: peanut allergy\n\nLine 0")


def test_last_times_product_can_be_turned_down_for_a_restriction(pantry_file):
    order.PRODUCT_MAP_FILE.write_text(json.dumps(
        {"black beans": {"id": "2", "product": "x", "query": "beans"}}), encoding="utf-8")
    preferences.save({"restrictions": "no soy"})
    found, calls = [product("1", "Other"), product("2")], []
    assert build(found, client(calls, choice=0))["choice"] == "1"
    assert calls[0].count("BOUGHT LAST TIME") == 1 and "Other" in calls[0]
    line = build(found, client(choice=None))
    assert (line["choice"], line["include"]) == (None, False)
    assert "_usual" not in line and len(line["candidates"]) == 2


def test_the_matcher_uses_the_chosen_model(pantry_file):
    seen = []

    def create(**request):
        seen.append(request["model"])
        return client().messages.stream(**request).__enter__().get_final_message()
    build([product("1")], fake_client(create))
    preferences.save({"planning_model": "claude-opus-5-5", "matching_model": "claude-haiku-5-5"})
    build([product("1")], fake_client(create))
    assert seen == ["claude-sonnet-5-6", "claude-haiku-5-5"]
