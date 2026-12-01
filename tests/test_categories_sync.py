"""Keeps the root cause categories of the agent in sync with scenarios/categories.yaml, the
prompts, and the docs, and checks how model output maps onto them."""

import json
from pathlib import Path

import pytest
import yaml

from kube_triage_agent.agent.models import CATEGORY_DESCRIPTIONS, RootCauseCategory
from kube_triage_agent.agent.report import (
    format_categories,
    format_category_names,
    parse_report_draft,
)
from kube_triage_agent.prompts import render_prompt

REPO = Path(__file__).resolve().parent.parent
CATEGORIES_FILE = REPO / "scenarios" / "categories.yaml"
ARCHITECTURE = REPO / "docs" / "architecture.md"
NEW_CATEGORIES = (
    "storage",
    "job_failure",
    "scaling_limit",
    "dependency_failure",
    "permission_denied",
    "node_pressure",
)


def load_categories() -> dict[str, str]:
    data = yaml.safe_load(CATEGORIES_FILE.read_text(encoding="utf-8"))
    return {item["name"]: item["description"] for item in data["categories"]}


def report_with(category: str) -> str:
    return json.dumps(
        {
            "summary": "The workload fails.",
            "probable_root_cause": "A cause from the evidence.",
            "root_cause_category": category,
            "confidence": "medium",
        }
    )


def test_enum_matches_categories_file() -> None:
    assert [category.value for category in RootCauseCategory] == list(load_categories())


def test_descriptions_match_categories_file() -> None:
    expected = load_categories()
    assert {category.value: text for category, text in CATEGORY_DESCRIPTIONS.items()} == expected


def test_new_categories_exist_and_unknown_stays_last() -> None:
    values = [category.value for category in RootCauseCategory]

    assert set(NEW_CATEGORIES) <= set(values)
    assert values[-1] == "unknown"


def test_system_prompt_states_when_each_category_applies() -> None:
    system = render_prompt("system", categories=format_categories())

    for category, description in CATEGORY_DESCRIPTIONS.items():
        assert f"- {category.value}: {description}" in system


def test_report_prompt_names_every_category() -> None:
    report = render_prompt("report", categories=format_category_names())

    assert f"Root cause categories: {format_category_names()}" in report
    for category in RootCauseCategory:
        assert category.value in format_category_names().split(", ")


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("storage", RootCauseCategory.STORAGE),
        ("Storage", RootCauseCategory.STORAGE),
        ("job_failure", RootCauseCategory.JOB_FAILURE),
        ("Job Failure", RootCauseCategory.JOB_FAILURE),
        ("scaling_limit", RootCauseCategory.SCALING_LIMIT),
        ("scaling-limit", RootCauseCategory.SCALING_LIMIT),
        ("dependency_failure", RootCauseCategory.DEPENDENCY_FAILURE),
        ("Dependency failure", RootCauseCategory.DEPENDENCY_FAILURE),
        ("permission_denied", RootCauseCategory.PERMISSION_DENIED),
        ("PERMISSION DENIED", RootCauseCategory.PERMISSION_DENIED),
        ("node_pressure", RootCauseCategory.NODE_PRESSURE),
        (" node-pressure ", RootCauseCategory.NODE_PRESSURE),
        ("unknown", RootCauseCategory.UNKNOWN),
    ],
)
def test_model_category_maps_onto_the_enum(reply: str, expected: RootCauseCategory) -> None:
    assert parse_report_draft(report_with(reply)).root_cause_category is expected


def test_category_outside_the_list_is_rejected() -> None:
    with pytest.raises(ValueError, match="root_cause_category"):
        parse_report_draft(report_with("network"))


def test_architecture_document_lists_every_category_with_its_description() -> None:
    document = ARCHITECTURE.read_text(encoding="utf-8")

    for category, description in CATEGORY_DESCRIPTIONS.items():
        assert f"| `{category.value}` | {description} |" in document, category.value
