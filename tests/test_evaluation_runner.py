"""Tests for running the evaluation with the fake provider and a fake cluster."""

import itertools
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml
from kubernetes import client as k8s
from langchain_core.messages import AIMessage

from kube_triage_agent.agent import TriageAgent, TriageReport
from kube_triage_agent.evaluation import (
    Evaluator,
    ModelUnderTest,
    Prices,
    RunRecord,
)
from kube_triage_agent.k8s import K8sClients
from kube_triage_agent.llm import LLM, FakeChatModel, FakeScript, LLMProviderName
from tests.builders import (
    FakeCluster,
    available_deployment,
    chaos_eval_scenario,
    configure_crashloop,
    crashloop_pod,
    eval_scenario,
    make_api,
)

CRASHLOOP = eval_scenario()
NAMESPACE = "eval-crashloop"
REPORT = {
    "summary": "payments-api exits on start.",
    "probable_root_cause": "The Deployment does not set DATABASE_URL.",
    "root_cause_category": "missing_config",
    "confidence": "high",
}
USAGE = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}


def crashing_clients() -> K8sClients:
    """Clients of a cluster where the payments-api pod of the scenario crash loops."""
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[crashloop_pod()])
    return clients


def fake_model(name: str, clients: K8sClients, *responses: Any) -> ModelUnderTest:
    """A model of the fake provider that investigates with the agent graph."""
    llm = LLM(
        model=FakeChatModel(script=FakeScript(responses)),
        provider=LLMProviderName.FAKE,
        model_name=name,
    )
    return ModelUnderTest(f"fake:{name}", TriageAgent(llm, clients).run)


def correct_answer() -> list[AIMessage]:
    """An investigation that finishes at once and a correct report, with token counts."""
    return [
        AIMessage(content="The evidence is sufficient.", usage_metadata=USAGE),
        AIMessage(content=json.dumps(REPORT), usage_metadata=USAGE),
    ]


def evaluator(cluster: FakeCluster, clients: K8sClients, **kwargs: Any) -> Evaluator:
    records: list[RunRecord] = []
    return Evaluator(
        cluster=cluster,
        clients=clients,
        on_record=records.append,
        now=lambda: datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        sleep=lambda seconds: None,
        **kwargs,
    )


def test_each_model_investigates_the_running_scenario() -> None:
    clients = crashing_clients()
    cluster = FakeCluster()
    models = [
        fake_model("good", clients, *correct_answer(), *correct_answer()),
        fake_model("default", clients),
    ]
    written: list[RunRecord] = []
    run = evaluator(cluster, clients)
    run.on_record = written.append

    result = run.run([CRASHLOOP], models, runs=2)

    assert cluster.calls == [("prepare", NAMESPACE), ("apply", NAMESPACE), ("teardown", NAMESPACE)]
    manifest = yaml.safe_load(cluster.manifests[0])
    assert manifest["metadata"]["namespace"] == NAMESPACE
    assert result.succeeded
    assert written == result.records
    assert [(r.model, r.run) for r in result.records] == [
        ("fake:good", 1),
        ("fake:good", 2),
        ("fake:default", 1),
        ("fake:default", 2),
    ]
    good = result.records[0]
    assert good.status == "scored"
    assert good.target == "pod eval-crashloop/payments-api-7fd767d755-fxhq5"
    assert good.reported_category == "missing_config"
    assert good.category_correct
    assert good.root_cause_correct
    assert (good.input_tokens, good.output_tokens, good.total_tokens) == (2000, 400, 2400)
    assert good.iterations == 1
    assert good.stop_reason == "model_finished"
    assert good.cost is None
    # The default report of the fake provider names the category unknown.
    default = result.records[2]
    assert default.reported_category == "unknown"
    assert not default.category_correct
    assert default.missing_facts == ["DATABASE_URL"]
    assert default.input_tokens is None


def test_the_cost_is_computed_from_the_prices() -> None:
    clients = crashing_clients()
    prices = Prices.model_validate(
        {
            "models": {
                "fake:good": {"input_per_million_tokens": 3.0, "output_per_million_tokens": 15.0}
            }
        }
    )

    result = evaluator(FakeCluster(), clients, prices=prices).run(
        [CRASHLOOP], [fake_model("good", clients, *correct_answer())], runs=1
    )

    assert result.records[0].cost == pytest.approx((2000 * 3.0 + 400 * 15.0) / 1_000_000)


# cleanup on failure


def test_the_namespace_is_deleted_when_the_failure_does_not_appear() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[])
    cluster = FakeCluster()
    model = fake_model("good", clients)
    ticks = itertools.count(0.0, 10.0)

    result = evaluator(cluster, clients, wait_timeout=15, clock=lambda: next(ticks)).run(
        [CRASHLOOP], [model], runs=2
    )

    assert cluster.calls[-1] == ("teardown", NAMESPACE)
    assert [record.status for record in result.records] == ["error", "error"]
    assert "did not become visible within 15 seconds" in str(result.records[0].error)
    assert not result.succeeded


def test_the_namespace_is_deleted_when_applying_fails() -> None:
    cluster = FakeCluster(fail="apply")
    clients = crashing_clients()

    result = evaluator(cluster, clients).run([CRASHLOOP], [fake_model("good", clients)], runs=1)

    assert cluster.calls == [("prepare", NAMESPACE), ("apply", NAMESPACE), ("teardown", NAMESPACE)]
    assert result.records[0].error == "kubectl apply failed"


def test_a_failed_investigation_is_recorded_and_the_next_one_runs() -> None:
    clients = crashing_clients()
    cluster = FakeCluster()

    def broken(alert: Mapping[str, Any]) -> TriageReport:
        raise RuntimeError("the cluster went away")

    models = [ModelUnderTest("fake:broken", broken), fake_model("good", clients)]

    result = evaluator(cluster, clients).run([CRASHLOOP], models, runs=1)

    assert [record.status for record in result.records] == ["error", "scored"]
    assert (
        result.records[0].error == "The investigation failed: RuntimeError: the cluster went away"
    )
    assert cluster.calls[-1] == ("teardown", NAMESPACE)


def test_the_namespace_is_deleted_when_the_evaluation_is_interrupted() -> None:
    clients = crashing_clients()
    cluster = FakeCluster()

    def interrupted(alert: Mapping[str, Any]) -> TriageReport:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        evaluator(cluster, clients).run(
            [CRASHLOOP, eval_scenario("oomkilled")], [ModelUnderTest("fake:x", interrupted)], 1
        )

    assert cluster.calls == [("prepare", NAMESPACE), ("apply", NAMESPACE), ("teardown", NAMESPACE)]


def test_a_namespace_that_the_evaluation_did_not_create_is_left_alone() -> None:
    clients = crashing_clients()
    cluster = FakeCluster(fail="prepare")

    result = evaluator(cluster, clients).run([CRASHLOOP], [fake_model("good", clients)], runs=2)

    assert cluster.calls == [("prepare", NAMESPACE)]
    assert [record.error for record in result.records] == [
        "The namespace eval-crashloop exists.",
        "The namespace eval-crashloop exists.",
    ]


def test_a_failed_deletion_is_reported_and_the_next_scenario_runs() -> None:
    clients = crashing_clients()
    cluster = FakeCluster(fail="teardown")
    other = eval_scenario("payments")

    result = evaluator(cluster, clients).run(
        [CRASHLOOP, other], [fake_model("good", clients)], runs=1
    )

    assert [record.status for record in result.records] == ["scored", "scored"]
    assert result.cleanup_failures == [
        "The namespace eval-crashloop was not deleted: kubectl teardown failed",
        "The namespace eval-payments was not deleted: kubectl teardown failed",
    ]
    assert not result.succeeded


# chaos scenarios

CHAOS = chaos_eval_scenario()
CHAOS_NAMESPACE = "eval-container-kill"
INJECT = {"chaos-mesh.org/inject": "enabled"}


def chaos_clients(*deployments: k8s.V1Deployment) -> K8sClients:
    """Clients of a cluster where the demo app is healthy and then crash loops."""
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[crashloop_pod()])
    if deployments:
        mocks.apps.read_namespaced_deployment.side_effect = itertools.chain(
            deployments, itertools.repeat(deployments[-1])
        )
    else:
        mocks.apps.read_namespaced_deployment.return_value = available_deployment()
    return clients


def test_a_chaos_scenario_breaks_the_healthy_demo_app_and_removes_the_experiment() -> None:
    clients = chaos_clients()
    cluster = FakeCluster()
    messages: list[str] = []

    result = evaluator(cluster, clients, log=messages.append).run(
        [CHAOS], [fake_model("good", clients, *correct_answer())], runs=1
    )

    assert cluster.calls == [
        ("prepare", CHAOS_NAMESPACE),
        ("apply", CHAOS_NAMESPACE),
        ("check", CHAOS_NAMESPACE),
        ("apply", CHAOS_NAMESPACE),
        ("remove", CHAOS_NAMESPACE),
        ("teardown", CHAOS_NAMESPACE),
    ]
    assert cluster.annotations == [INJECT, INJECT]
    app, experiment, removed = (list(yaml.safe_load_all(text)) for text in cluster.manifests)
    assert [document["kind"] for document in app] == ["Deployment"]
    assert [document["kind"] for document in experiment] == ["PodChaos"]
    assert removed == experiment
    assert {document["metadata"]["namespace"] for document in app + experiment} == {CHAOS_NAMESPACE}
    assert result.succeeded
    assert result.records[0].status == "scored"
    assert result.records[0].category_correct
    assert "container-kill: applying the experiment PodChaos kill-payments-api." in messages


def test_the_experiment_starts_once_the_demo_app_is_healthy() -> None:
    clients = chaos_clients(
        available_deployment(available=0), available_deployment(available=0), available_deployment()
    )
    sleeps: list[float] = []
    run = evaluator(FakeCluster(), clients)
    run.sleep = sleeps.append

    result = run.run([CHAOS], [fake_model("good", clients)], runs=1)

    assert result.records[0].status == "scored"
    assert sleeps == [5.0, 5.0]


def test_an_unhealthy_demo_app_gets_no_experiment() -> None:
    clients = chaos_clients(available_deployment(available=0))
    cluster = FakeCluster()
    ticks = itertools.count(0.0, 10.0)

    result = evaluator(cluster, clients, wait_timeout=15, clock=lambda: next(ticks)).run(
        [CHAOS], [fake_model("good", clients)], runs=1
    )

    assert cluster.calls == [
        ("prepare", CHAOS_NAMESPACE),
        ("apply", CHAOS_NAMESPACE),
        ("check", CHAOS_NAMESPACE),
        ("teardown", CHAOS_NAMESPACE),
    ]
    assert result.records[0].error == (
        "container-kill: the demo app did not become healthy within 15 seconds, so the "
        "experiment was not applied. Deployment payments-api has 0 of 1 replicas available."
    )


def test_a_cluster_without_chaos_mesh_is_reported_before_the_wait() -> None:
    clients = chaos_clients()
    cluster = FakeCluster(fail="check")

    result = evaluator(cluster, clients).run([CHAOS], [fake_model("good", clients)], runs=1)

    assert cluster.calls == [
        ("prepare", CHAOS_NAMESPACE),
        ("apply", CHAOS_NAMESPACE),
        ("check", CHAOS_NAMESPACE),
        ("teardown", CHAOS_NAMESPACE),
    ]
    assert result.records[0].error == (
        "The cluster does not accept the experiment. Chaos scenarios need Chaos Mesh, which "
        "make chaos-install installs. kubectl check failed"
    )


def test_the_experiment_is_removed_when_applying_it_fails() -> None:
    clients = chaos_clients()
    cluster = FakeCluster(fail="apply", fail_apply_after=1)

    result = evaluator(cluster, clients).run([CHAOS], [fake_model("good", clients)], runs=1)

    assert cluster.calls[-3:] == [
        ("apply", CHAOS_NAMESPACE),
        ("remove", CHAOS_NAMESPACE),
        ("teardown", CHAOS_NAMESPACE),
    ]
    assert result.records[0].error == "kubectl apply failed"


def test_a_failed_removal_is_reported_and_the_namespace_is_still_deleted() -> None:
    clients = chaos_clients()
    cluster = FakeCluster(fail="remove")

    result = evaluator(cluster, clients).run([CHAOS], [fake_model("good", clients)], runs=1)

    assert cluster.calls[-2:] == [("remove", CHAOS_NAMESPACE), ("teardown", CHAOS_NAMESPACE)]
    assert result.records[0].status == "scored"
    assert result.cleanup_failures == [
        "The experiment in the namespace eval-container-kill was not removed: kubectl remove failed"
    ]
    assert not result.succeeded
