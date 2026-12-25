"""Shared fixtures: every test runs against throwaway state files in tmp_path."""

import json

import pytest

import order
import pantry
import pantry_snapshot
import preferences
import shopping_list

PANTRY = {
    "olive oil":      {"status": "have", "category": "oils"},
    "sesame oil":     {"status": "out",  "category": "oils"},
    "cumin":          {"status": "have", "category": "spices"},
    "soy sauce":      {"status": "out",  "category": "sauces"},
    "frozen edamame": {"status": "out",  "category": "frozen"},
    "rice":           {"status": "have", "category": "dry goods"},
}


@pytest.fixture
def pantry_file(tmp_path, monkeypatch):
    """Point pantry.py (and everything built on it) at a seeded temp pantry."""
    path = tmp_path / "pantry.json"
    path.write_text(json.dumps(PANTRY), encoding="utf-8")
    monkeypatch.setattr(pantry, "PANTRY_FILE", path)
    monkeypatch.setattr(pantry_snapshot, "SNAPSHOT_FILE", tmp_path / "pantry_snapshot.json")
    monkeypatch.setattr(shopping_list, "SHOPPING_LIST_FILE", tmp_path / "shopping_list.json")
    monkeypatch.setattr(order, "ORDER_FILE", tmp_path / "order.json")
    monkeypatch.setattr(order, "PRODUCT_MAP_FILE", tmp_path / "product_map.json")
    monkeypatch.setattr(order, "DEBUG_FILE", tmp_path / "order_debug.json")
    monkeypatch.setattr(preferences, "PROFILE_FILE", tmp_path / "profile.json")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))
