"""Scoring a triage report against the expected result of its scenario."""

from dataclasses import dataclass

from kube_triage_agent.agent.models import TriageReport
from kube_triage_agent.evaluation.scenarios import Scenario


@dataclass(frozen=True)
class Score:
    """How a report compares with the expected result.

    A fallback report is never correct, because the model did not write it.
    """

    category_correct: bool
    root_cause_correct: bool
    missing_facts: tuple[str, ...]
    fallback: bool
    fallback_reason: str | None = None


def report_text(report: TriageReport, scenario: Scenario) -> str:
    """Return the probable root cause and the summary in lower case, for matching key facts.

    The namespace and the alert name are removed, because the evaluation supplies them. The
    namespace eval-hpa-maxed or the alert HorizontalPodAutoscalerMaxedOut would otherwise
    match the key fact max of the hpa-maxed scenario without any analysis.
    """
    text = f"{report.probable_root_cause}\n{report.summary}".lower()
    for supplied in (scenario.namespace, scenario.alert):
        text = text.replace(supplied.lower(), " ")
    return text


def score_report(report: TriageReport, scenario: Scenario) -> Score:
    """Compare the category and the root cause of a report with the expected result."""
    fallback = report.metadata.generated_by == "fallback"
    text = report_text(report, scenario)
    missing = tuple(fact for fact in scenario.key_facts if fact.lower() not in text)
    category_correct = report.root_cause_category in scenario.acceptable_categories
    return Score(
        category_correct=category_correct and not fallback,
        root_cause_correct=not missing and not fallback,
        missing_facts=missing,
        fallback=fallback,
        fallback_reason=report.metadata.fallback_reason if fallback else None,
    )
