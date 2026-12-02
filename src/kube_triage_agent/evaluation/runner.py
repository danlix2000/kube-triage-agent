"""Running each scenario with each model and recording the results."""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from kube_triage_agent.agent import TriageReport, manual_alert
from kube_triage_agent.evaluation.cluster import ClusterError, ScenarioCluster
from kube_triage_agent.evaluation.prices import Prices
from kube_triage_agent.evaluation.records import RunRecord
from kube_triage_agent.evaluation.scenarios import (
    Scenario,
    render_experiment,
    render_manifest,
)
from kube_triage_agent.evaluation.scoring import score_report
from kube_triage_agent.evaluation.waiting import (
    DEFAULT_WAIT_TIMEOUT_SECONDS,
    AlertTarget,
    WaitTimeoutError,
    failure_signal,
    wait_for_failure,
    wait_until_healthy,
)
from kube_triage_agent.k8s import K8sClients


@dataclass(frozen=True)
class ModelUnderTest:
    """A model to evaluate, named as provider:model, and an investigation with it."""

    name: str
    investigate: Callable[[Mapping[str, Any]], TriageReport]


@dataclass
class EvaluationResult:
    """The records of every run, and the namespaces that could not be deleted."""

    records: list[RunRecord] = field(default_factory=list)
    cleanup_failures: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        """Whether every run was scored and every namespace was deleted."""
        return not self.cleanup_failures and all(r.status == "scored" for r in self.records)


@dataclass
class _Progress:
    """What the evaluation has created for one scenario, so that it can remove it again."""

    experiment_applied: bool = False


@dataclass
class Evaluator:
    """Applies each scenario, waits for its failure, investigates it, and deletes it.

    A chaos scenario deploys its demo app, waits until the app is healthy, and then
    applies its experiment. The experiment is removed before the namespace is deleted.

    Every model investigates the same running scenario, all runs of one model after
    another, so that a local model is loaded only once per scenario. The namespace of the
    scenario is deleted afterwards, also when a step fails or the evaluation is
    interrupted.
    """

    cluster: ScenarioCluster
    clients: K8sClients
    on_record: Callable[[RunRecord], None] = lambda record: None
    log: Callable[[str], None] = lambda message: None
    wait_timeout: float = DEFAULT_WAIT_TIMEOUT_SECONDS
    prices: Prices | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    def run(
        self, scenarios: Sequence[Scenario], models: Sequence[ModelUnderTest], runs: int
    ) -> EvaluationResult:
        result = EvaluationResult()
        for scenario in scenarios:
            self._run_scenario(scenario, models, runs, result)
        return result

    def _run_scenario(
        self,
        scenario: Scenario,
        models: Sequence[ModelUnderTest],
        runs: int,
        result: EvaluationResult,
    ) -> None:
        try:
            self.cluster.prepare(scenario.namespace)
        except ClusterError as error:
            # Nothing was created, so there is nothing to delete.
            self._fail_all(scenario, models, runs, str(error), result)
            return
        progress = _Progress()
        try:
            started = self._start(scenario, progress)
            if isinstance(started, str):
                self._fail_all(scenario, models, runs, started, result)
                return
            for model in models:
                for run in range(1, runs + 1):
                    self._record(self._investigate(scenario, started, model, run), result)
        finally:
            self._teardown(scenario, progress, result)

    def _start(self, scenario: Scenario, progress: _Progress) -> AlertTarget | str:
        """Apply the scenario and wait for its failure. Return its target, or the error."""
        namespace = scenario.namespace
        try:
            if scenario.chaos:
                self._start_experiment(scenario, progress)
            else:
                self.log(f"{scenario.name}: applying the scenario in the namespace {namespace}.")
                self.cluster.apply(namespace, render_manifest(scenario, namespace))
            self.log(
                f"{scenario.name}: waiting up to {self.wait_timeout:g} seconds until "
                f"{failure_signal(scenario)}."
            )
            target = wait_for_failure(
                self.clients,
                scenario,
                timeout=self.wait_timeout,
                clock=self.clock,
                sleep=self.sleep,
            )
        except (ClusterError, WaitTimeoutError) as error:
            return str(error)
        self.log(f"{scenario.name}: the failure is visible. Investigating {target.describe()}.")
        return target

    def _start_experiment(self, scenario: Scenario, progress: _Progress) -> None:
        """Deploy the demo app, wait until it is healthy, and apply the experiment."""
        namespace = scenario.namespace
        annotations = scenario.namespace_annotations
        experiment = render_experiment(scenario, namespace)
        self.log(f"{scenario.name}: deploying the demo app in the namespace {namespace}.")
        self.cluster.apply(namespace, render_manifest(scenario, namespace), annotations=annotations)
        try:
            self.cluster.check(namespace, experiment)
        except ClusterError as error:
            raise ClusterError(
                "The cluster does not accept the experiment. Chaos scenarios need Chaos "
                f"Mesh, which make chaos-install installs. {error}"
            ) from error
        self.log(
            f"{scenario.name}: waiting up to {self.wait_timeout:g} seconds until the demo app "
            "is healthy."
        )
        wait_until_healthy(
            self.clients,
            scenario,
            timeout=self.wait_timeout,
            clock=self.clock,
            sleep=self.sleep,
        )
        self.log(f"{scenario.name}: applying the experiment {scenario.describe_experiment()}.")
        progress.experiment_applied = True
        self.cluster.apply(namespace, experiment, annotations=annotations)

    def _teardown(self, scenario: Scenario, progress: _Progress, result: EvaluationResult) -> None:
        namespace = scenario.namespace
        if progress.experiment_applied:
            self.log(f"{scenario.name}: removing the experiment.")
            try:
                self.cluster.remove(namespace, render_experiment(scenario, namespace))
            except ClusterError as error:
                message = f"The experiment in the namespace {namespace} was not removed: {error}"
                result.cleanup_failures.append(message)
                self.log(f"{scenario.name}: {message}")
        self.log(f"{scenario.name}: deleting the namespace {namespace}.")
        try:
            self.cluster.teardown(namespace)
        except ClusterError as error:
            message = f"The namespace {namespace} was not deleted: {error}"
            result.cleanup_failures.append(message)
            self.log(f"{scenario.name}: {message}")

    def _record(self, record: RunRecord, result: EvaluationResult) -> None:
        result.records.append(record)
        self.on_record(record)

    def _base(self, scenario: Scenario, model: str, run: int) -> dict[str, Any]:
        return {
            "started_at": self.now(),
            "scenario": scenario.name,
            "namespace": scenario.namespace,
            "alert": scenario.alert,
            "model": model,
            "run": run,
            "acceptable_categories": [
                category.value for category in scenario.acceptable_categories
            ],
            "key_facts": list(scenario.key_facts),
        }

    def _fail_all(
        self,
        scenario: Scenario,
        models: Sequence[ModelUnderTest],
        runs: int,
        error: str,
        result: EvaluationResult,
    ) -> None:
        self.log(f"{scenario.name}: {error}")
        for model in models:
            for run in range(1, runs + 1):
                record = RunRecord(
                    **self._base(scenario, model.name, run), status="error", error=error
                )
                self._record(record, result)

    def _investigate(
        self, scenario: Scenario, target: AlertTarget, model: ModelUnderTest, run: int
    ) -> RunRecord:
        """Investigate the target the same way kube-triage investigate does, and score it."""
        base = self._base(scenario, model.name, run) | {"target": target.describe()}
        alert = manual_alert(
            target.namespace,
            target.pod,
            container=target.container,
            alert_name=scenario.alert,
            labels=dict(target.labels),
        )
        started = self.clock()
        try:
            report = model.investigate(alert)
        except Exception as error:
            return RunRecord(
                **base,
                status="error",
                error=f"The investigation failed: {type(error).__name__}: {error}",
                duration_seconds=round(self.clock() - started, 2),
            )
        duration = round(self.clock() - started, 2)
        score = score_report(report, scenario)
        metadata = report.metadata
        cost = (
            self.prices.cost(model.name, metadata.input_tokens, metadata.output_tokens)
            if self.prices is not None
            else None
        )
        return RunRecord(
            **base,
            status="scored",
            reported_category=report.root_cause_category.value,
            confidence=report.confidence.value,
            category_correct=score.category_correct,
            root_cause_correct=score.root_cause_correct,
            missing_facts=list(score.missing_facts),
            fallback=score.fallback,
            fallback_reason=score.fallback_reason,
            duration_seconds=duration,
            input_tokens=metadata.input_tokens,
            output_tokens=metadata.output_tokens,
            iterations=metadata.iterations,
            tool_calls=metadata.tool_calls,
            stop_reason=metadata.stop_reason,
            cost=cost,
            prompt_version=metadata.prompt_version,
            summary=report.summary,
            probable_root_cause=report.probable_root_cause,
            agent_errors=list(metadata.errors),
        )
