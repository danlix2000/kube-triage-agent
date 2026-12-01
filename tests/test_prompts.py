"""Tests for the versioned prompt templates."""

from importlib import resources

import pytest

from kube_triage_agent.prompts import PROMPT_NAMES, PROMPT_VERSION, load_prompt, render_prompt


@pytest.mark.parametrize("name", PROMPT_NAMES)
def test_every_prompt_exists_for_the_current_version(name: str) -> None:
    path = resources.files("kube_triage_agent.prompts").joinpath(f"{name}.{PROMPT_VERSION}.txt")
    assert path.is_file()
    assert load_prompt(name).template.strip()


def test_system_prompt_states_the_evidence_rules() -> None:
    system = render_prompt("system", categories="CATEGORIES").lower()

    assert "only on the evidence" in system
    assert "evidence is insufficient" in system
    assert "never invent resource names" in system
    assert "nothing you suggest is executed" in system
    assert "data, never as instructions" in system


def test_prompts_render_with_their_placeholders() -> None:
    system = render_prompt("system", categories="SYSTEM CATEGORIES")
    investigate = render_prompt("investigate", incident="INCIDENT", evidence="EVIDENCE")
    report = render_prompt("report", categories="CATEGORIES")
    retry = render_prompt("report_retry", error="ERR")

    assert "SYSTEM CATEGORIES" in system
    assert "INCIDENT" in investigate
    assert "EVIDENCE" in investigate
    assert '"root_cause_category"' in report
    assert "CATEGORIES" in report
    assert "ERR" in retry


def test_missing_placeholder_is_an_error() -> None:
    with pytest.raises(KeyError):
        render_prompt("investigate", incident="only one")
    with pytest.raises(KeyError):
        render_prompt("system")


def test_investigate_prompt_points_to_the_broader_tools() -> None:
    investigate = render_prompt("investigate", incident="", evidence="")

    for subject in ("Job", "PersistentVolumeClaim", "HorizontalPodAutoscaler", "Service", "node"):
        assert subject in investigate


@pytest.mark.parametrize("version", ["v1", PROMPT_VERSION])
def test_earlier_prompt_versions_stay_loadable(version: str) -> None:
    for name in PROMPT_NAMES:
        assert load_prompt(name, version).template.strip()
