"""Tests for scoring a triage report against the expected result of its scenario."""

import pytest

from kube_triage_agent.agent import RootCauseCategory, TriageAgent
from kube_triage_agent.agent.alert import manual_alert
from kube_triage_agent.evaluation import score_report
from kube_triage_agent.llm import LLM, FakeChatModel, FakeScript, LLMProviderName
from tests.builders import configure_crashloop, eval_scenario, make_clients, triage_report

CRASHLOOP = eval_scenario(
    categories=(RootCauseCategory.MISSING_CONFIG, RootCauseCategory.INVALID_CONFIG),
    key_facts=("DATABASE_URL", "payments-api"),
)


def test_a_correct_report_scores_category_and_root_cause() -> None:
    score = score_report(triage_report(), CRASHLOOP)

    assert score.category_correct is True
    assert score.root_cause_correct is True
    assert score.missing_facts == ()
    assert score.fallback is False
    assert score.fallback_reason is None


def test_any_acceptable_category_is_correct() -> None:
    report = triage_report().model_copy(
        update={"root_cause_category": RootCauseCategory.INVALID_CONFIG}
    )

    assert score_report(report, CRASHLOOP).category_correct is True


def test_a_category_outside_the_acceptable_list_is_wrong() -> None:
    report = triage_report().model_copy(update={"root_cause_category": RootCauseCategory.UNKNOWN})

    score = score_report(report, CRASHLOOP)

    assert score.category_correct is False
    assert score.root_cause_correct is True


def test_key_facts_match_the_root_cause_or_the_summary_without_regard_to_case() -> None:
    report = triage_report().model_copy(
        update={
            "summary": "The PAYMENTS-API container exits on start.",
            "probable_root_cause": "The variable database_url is missing.",
        }
    )

    assert score_report(report, CRASHLOOP).root_cause_correct is True


def test_every_missing_key_fact_is_listed() -> None:
    report = triage_report().model_copy(
        update={"summary": "A container exits.", "probable_root_cause": "A variable is missing."}
    )

    score = score_report(report, CRASHLOOP)

    assert score.root_cause_correct is False
    assert score.missing_facts == ("DATABASE_URL", "payments-api")


@pytest.mark.parametrize(
    "text",
    [
        "HorizontalPodAutoscalerMaxedOut fired for search-indexer.",
        "search-indexer in namespace eval-hpa-maxed has a problem.",
    ],
)
def test_the_namespace_and_the_alert_name_do_not_count_as_key_facts(text: str) -> None:
    scenario = eval_scenario(
        "hpa-maxed",
        alert="HorizontalPodAutoscalerMaxedOut",
        workload="search-indexer",
        categories=(RootCauseCategory.SCALING_LIMIT,),
        key_facts=("search-indexer", "max"),
    )
    report = triage_report().model_copy(update={"summary": text, "probable_root_cause": text})

    assert score_report(report, scenario).missing_facts == ("max",)


def test_a_fallback_report_is_a_failure_with_its_reason() -> None:
    # The fake provider returns invalid reports twice, so the agent falls back to the
    # evidence, whose summary names the facts that the model would have to find.
    clients, core, apps = make_clients()
    configure_crashloop(core, apps)
    script = FakeScript(["no tools needed", "{broken", "{still broken"])
    llm = LLM(model=FakeChatModel(script=script), provider=LLMProviderName.FAKE, model_name="fake")
    report = TriageAgent(llm, clients).run(
        manual_alert(
            "eval-crashloop", "payments-api-7fd767d755-fxhq5", alert_name="ContainerCrashLooping"
        )
    )
    scenario = eval_scenario(categories=(RootCauseCategory.UNKNOWN,), key_facts=("payments-api",))

    score = score_report(report, scenario)

    assert report.metadata.generated_by == "fallback"
    assert score.fallback is True
    assert score.fallback_reason == "the model reply could not be parsed twice"
    assert score.missing_facts == ()
    assert score.category_correct is False
    assert score.root_cause_correct is False
