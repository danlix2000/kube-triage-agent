"""The evaluation harness: how well each model diagnoses the failure scenarios."""

from kube_triage_agent.evaluation.cluster import (
    ClusterError,
    Kubectl,
    NamespaceInUseError,
    ScenarioCluster,
    kube_context,
)
from kube_triage_agent.evaluation.prices import (
    DEFAULT_PRICES_FILE,
    Prices,
    PricesError,
    load_prices,
)
from kube_triage_agent.evaluation.records import RUNS_FILE, SUMMARY_FILE, JsonLinesWriter, RunRecord
from kube_triage_agent.evaluation.runner import EvaluationResult, Evaluator, ModelUnderTest
from kube_triage_agent.evaluation.scenarios import (
    DEFAULT_SCENARIOS_DIR,
    Scenario,
    ScenarioError,
    load_scenarios,
)
from kube_triage_agent.evaluation.scoring import Score, score_report
from kube_triage_agent.evaluation.summary import format_markdown, format_text
from kube_triage_agent.evaluation.waiting import (
    DEFAULT_WAIT_TIMEOUT_SECONDS,
    WaitTimeoutError,
    failure_signal,
    wait_for_failure,
    wait_until_healthy,
)

__all__ = [
    "DEFAULT_PRICES_FILE",
    "DEFAULT_SCENARIOS_DIR",
    "DEFAULT_WAIT_TIMEOUT_SECONDS",
    "RUNS_FILE",
    "SUMMARY_FILE",
    "ClusterError",
    "EvaluationResult",
    "Evaluator",
    "JsonLinesWriter",
    "Kubectl",
    "ModelUnderTest",
    "NamespaceInUseError",
    "Prices",
    "PricesError",
    "RunRecord",
    "Scenario",
    "ScenarioCluster",
    "ScenarioError",
    "Score",
    "WaitTimeoutError",
    "failure_signal",
    "format_markdown",
    "format_text",
    "kube_context",
    "load_prices",
    "load_scenarios",
    "score_report",
    "wait_for_failure",
    "wait_until_healthy",
]
