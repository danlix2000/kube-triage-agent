"""Keeps the root cause categories of the agent in sync with scenarios/categories.yaml."""

from pathlib import Path

import yaml

from kube_triage_agent.agent.models import CATEGORY_DESCRIPTIONS, RootCauseCategory

CATEGORIES_FILE = Path(__file__).resolve().parent.parent / "scenarios" / "categories.yaml"


def load_categories() -> dict[str, str]:
    data = yaml.safe_load(CATEGORIES_FILE.read_text(encoding="utf-8"))
    return {item["name"]: item["description"] for item in data["categories"]}


def test_enum_matches_categories_file() -> None:
    assert [category.value for category in RootCauseCategory] == list(load_categories())


def test_descriptions_match_categories_file() -> None:
    expected = load_categories()
    assert {category.value: text for category, text in CATEGORY_DESCRIPTIONS.items()} == expected
