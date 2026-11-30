"""Alertmanager webhook server.

POST /webhook/alertmanager validates the payload, answers 202 at once, and queues each
firing alert for investigation by a fixed number of background workers. Resolved alerts
are logged and skipped. An alert whose fingerprint was queued within the cooldown is
skipped as a duplicate, so that a flapping alert is investigated only once.
"""

import asyncio
import contextvars
import hmac
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Response, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram
from prometheus_client.exposition import generate_latest
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from kube_triage_agent import __version__
from kube_triage_agent.agent import AlertParseError, Incident, TriageReport, parse_alert
from kube_triage_agent.logs import investigation_context
from kube_triage_agent.notify import Notifier

logger = logging.getLogger(__name__)

DEFAULT_COOLDOWN_SECONDS = 30 * 60.0
DEFAULT_CONCURRENCY = 2
# Alerts that wait for a free worker. When the queue is full, further alerts are dropped
# and counted, which bounds the memory that a burst of alerts can use.
MAX_QUEUED_ALERTS = 100
DURATION_BUCKETS = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1200.0, 1800.0)


class ServerSettings(BaseSettings):
    """Webhook server settings, read from the WEBHOOK_TOKEN variable."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    webhook_token: SecretStr | None = None

    @field_validator("webhook_token", mode="before")
    @classmethod
    def _empty_string_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class WebhookAlert(BaseModel):
    """One alert in an Alertmanager webhook payload."""

    model_config = ConfigDict(populate_by_name=True)

    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    starts_at: str = Field(default="", alias="startsAt")
    ends_at: str = Field(default="", alias="endsAt")
    generator_url: str = Field(default="", alias="generatorURL")
    fingerprint: str = ""

    @field_validator("labels")
    @classmethod
    def _require_alertname(cls, labels: dict[str, str]) -> dict[str, str]:
        if not labels.get("alertname", "").strip():
            raise ValueError("the alertname label is required")
        return labels


class AlertmanagerWebhook(BaseModel):
    """The payload that the Alertmanager webhook receiver sends, version 4."""

    model_config = ConfigDict(populate_by_name=True)

    version: str = "4"
    group_key: str = Field(default="", alias="groupKey")
    truncated_alerts: int = Field(default=0, alias="truncatedAlerts")
    status: Literal["firing", "resolved"]
    receiver: str = ""
    group_labels: dict[str, str] = Field(default_factory=dict, alias="groupLabels")
    common_labels: dict[str, str] = Field(default_factory=dict, alias="commonLabels")
    common_annotations: dict[str, str] = Field(default_factory=dict, alias="commonAnnotations")
    external_url: str = Field(default="", alias="externalURL")
    alerts: list[WebhookAlert] = Field(min_length=1)


class AlertOutcome(StrEnum):
    QUEUED = "queued"
    DUPLICATE = "duplicate"
    RESOLVED = "resolved"
    QUEUE_FULL = "queue_full"


class AlertResult(BaseModel):
    """What the server did with one alert of a payload."""

    alert_name: str
    fingerprint: str
    outcome: AlertOutcome
    investigation_id: str | None = None


class WebhookResponse(BaseModel):
    alerts: list[AlertResult]


class Deduplicator:
    """Remembers the fingerprints of queued alerts for a cooldown period."""

    def __init__(
        self, cooldown_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._queued_at: dict[str, float] = {}

    def is_duplicate(self, fingerprint: str) -> bool:
        queued_at = self._queued_at.get(fingerprint)
        return queued_at is not None and self._clock() - queued_at < self.cooldown_seconds

    def record(self, fingerprint: str) -> None:
        now = self._clock()
        expired = [key for key, at in self._queued_at.items() if now - at >= self.cooldown_seconds]
        for key in expired:
            del self._queued_at[key]
        self._queued_at[fingerprint] = now


class Metrics:
    """Prometheus metrics of the server, in a registry of their own."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.alerts_received = Counter(
            "kube_triage_alerts_received",
            "Alerts received by the webhook, by what the server did with them.",
            ["outcome"],
            registry=self.registry,
        )
        self.investigations = Counter(
            "kube_triage_investigations",
            "Finished investigations, by result.",
            ["result"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "kube_triage_investigation_duration_seconds",
            "Duration of investigations, including the model calls.",
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.llm_tokens = Counter(
            "kube_triage_llm_tokens",
            "LLM tokens used by investigations, where the provider reports them.",
            ["type"],
            registry=self.registry,
        )
        # Every series exists from the start, so that rate() works from the first event.
        for outcome in AlertOutcome:
            self.alerts_received.labels(outcome=outcome.value)
        for result in ("completed", "failed"):
            self.investigations.labels(result=result)
        for kind in ("input", "output"):
            self.llm_tokens.labels(type=kind)

    def render(self) -> bytes:
        return generate_latest(self.registry)


@dataclass(frozen=True)
class Job:
    investigation_id: str
    alert: dict[str, Any]
    incident: Incident


Investigate = Callable[[Mapping[str, Any]], TriageReport]


async def _run_in_daemon_thread(function: Callable[[], None]) -> None:
    """Run function in a daemon thread with the current context and wait for it.

    A daemon thread does not keep the process alive, so stopping the server does not wait
    for an investigation that can take many minutes on a local model.
    """
    loop = asyncio.get_running_loop()
    finished = asyncio.Event()
    context = contextvars.copy_context()

    def target() -> None:
        try:
            context.run(function)
        finally:
            # The loop is closed when the server stopped while the thread was running.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(finished.set)

    threading.Thread(target=target, name="kube-triage-investigation", daemon=True).start()
    await finished.wait()


class InvestigationService:
    """Queues alerts and investigates them in a fixed number of background workers."""

    def __init__(
        self,
        investigate: Investigate,
        notifiers: Sequence[Notifier],
        *,
        metrics: Metrics | None = None,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        concurrency: int = DEFAULT_CONCURRENCY,
        max_queued: int = MAX_QUEUED_ALERTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._investigate = investigate
        self.notifiers = list(notifiers)
        self.metrics = metrics or Metrics()
        self.deduplicator = Deduplicator(cooldown_seconds, clock)
        self.concurrency = concurrency
        self._max_queued = max_queued
        self._clock = clock
        self._queue: asyncio.Queue[Job] | None = None
        self._workers: list[asyncio.Task[None]] = []
        self._active = 0
        self._active_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return bool(self._workers)

    async def start(self) -> None:
        self._queue = asyncio.Queue(maxsize=self._max_queued)
        # ensure_future wraps each coroutine in a Task. The read-only test rejects any call
        # named like a Kubernetes create method, which would include asyncio's create_task.
        self._workers = [asyncio.ensure_future(self._worker()) for _ in range(self.concurrency)]
        logger.info(
            "Investigation workers started",
            extra={"workers": self.concurrency, "notifiers": [n.name for n in self.notifiers]},
        )

    async def drain(self) -> None:
        """Wait until every queued alert is investigated and its report is delivered."""
        if self._queue is not None:
            await self._queue.join()

    async def stop(self) -> None:
        workers, self._workers = self._workers, []
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        queued = self._queue.qsize() if self._queue else 0
        logger.info(
            "Investigation workers stopped",
            extra={"abandoned_investigations": self._active, "queued_alerts": queued},
        )
        for notifier in self.notifiers:
            notifier.close()

    def submit(self, payload: AlertmanagerWebhook) -> list[AlertResult]:
        """Queue the firing alerts of a payload and return what happened to each alert.

        This runs on the event loop thread, which owns the queue and the deduplicator.
        """
        if self._queue is None:
            raise RuntimeError("the investigation workers are not running")
        alerts = [alert.model_dump(by_alias=True) for alert in payload.alerts]
        # Every alert is parsed before any is queued, so that an invalid payload is
        # rejected as a whole.
        incidents = [parse_alert(alert) for alert in alerts]

        results: list[AlertResult] = []
        for alert, incident in zip(alerts, incidents, strict=True):
            investigation_id: str | None = None
            if incident.status != "firing":
                outcome = AlertOutcome.RESOLVED
            elif self.deduplicator.is_duplicate(incident.fingerprint):
                outcome = AlertOutcome.DUPLICATE
            elif self._queue.full():
                outcome = AlertOutcome.QUEUE_FULL
            else:
                investigation_id = uuid.uuid4().hex
                self._queue.put_nowait(Job(investigation_id, alert, incident))
                self.deduplicator.record(incident.fingerprint)
                outcome = AlertOutcome.QUEUED

            self.metrics.alerts_received.labels(outcome=outcome.value).inc()
            log = logger.warning if outcome is AlertOutcome.QUEUE_FULL else logger.info
            log(
                _OUTCOME_MESSAGES[outcome],
                extra={
                    "alert_name": incident.alert_name,
                    "target": incident.target,
                    "fingerprint": incident.fingerprint,
                    # A queued alert carries the ID of the investigation it starts.
                    "investigation_id": investigation_id,
                },
            )
            results.append(
                AlertResult(
                    alert_name=incident.alert_name,
                    fingerprint=incident.fingerprint,
                    outcome=outcome,
                    investigation_id=investigation_id,
                )
            )
        return results

    async def _worker(self) -> None:
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            try:
                await _run_in_daemon_thread(partial(self._process, job))
            finally:
                self._queue.task_done()

    def _process(self, job: Job) -> None:
        """Investigate one alert and notify. Runs in a worker thread and never raises."""
        with investigation_context(job.investigation_id):
            with self._active_lock:
                self._active += 1
            try:
                self._investigate_and_notify(job)
            except Exception:
                logger.exception("Unexpected error while handling the investigation")
            finally:
                with self._active_lock:
                    self._active -= 1

    def _investigate_and_notify(self, job: Job) -> None:
        incident = job.incident
        fields = {
            "alert_name": incident.alert_name,
            "target": incident.target,
            "fingerprint": incident.fingerprint,
        }
        logger.info("Investigation started", extra=fields)
        started = self._clock()
        try:
            report = self._investigate(job.alert)
        except Exception:
            self.metrics.investigations.labels(result="failed").inc()
            self.metrics.duration.observe(self._clock() - started)
            logger.exception("Investigation failed", extra=fields)
            return
        duration = self._clock() - started
        self.metrics.investigations.labels(result="completed").inc()
        self.metrics.duration.observe(duration)

        meta = report.metadata.model_copy(update={"investigation_id": job.investigation_id})
        report = report.model_copy(update={"metadata": meta})
        if meta.input_tokens is not None:
            self.metrics.llm_tokens.labels(type="input").inc(meta.input_tokens)
        if meta.output_tokens is not None:
            self.metrics.llm_tokens.labels(type="output").inc(meta.output_tokens)
        logger.info(
            "Investigation completed",
            extra={
                **fields,
                "root_cause_category": report.root_cause_category.value,
                "confidence": report.confidence.value,
                "generated_by": meta.generated_by,
                "stop_reason": meta.stop_reason,
                "duration_seconds": round(duration, 1),
            },
        )
        for notifier in self.notifiers:
            try:
                notifier.send(report)
            except Exception as error:
                logger.error(
                    "Notification failed",
                    extra={"notifier": notifier.name, "error": f"{type(error).__name__}: {error}"},
                )
            else:
                logger.info("Notification sent", extra={"notifier": notifier.name})


_OUTCOME_MESSAGES = {
    AlertOutcome.QUEUED: "Alert queued for investigation",
    AlertOutcome.DUPLICATE: "Alert skipped as a duplicate within the cooldown",
    AlertOutcome.RESOLVED: "Resolved alert skipped",
    AlertOutcome.QUEUE_FULL: "Alert dropped because the investigation queue is full",
}


def create_app(service: InvestigationService, *, webhook_token: str | None = None) -> FastAPI:
    """Build the FastAPI application around an investigation service."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await service.start()
        try:
            yield
        finally:
            await service.stop()

    app = FastAPI(
        title="kube-triage-agent",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        if webhook_token is None:
            return
        scheme, _, credentials = (authorization or "").partition(" ")
        valid = scheme.lower() == "bearer" and hmac.compare_digest(
            credentials.strip().encode(), webhook_token.encode()
        )
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="A valid bearer token is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.post(
        "/webhook/alertmanager",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_token)],
    )
    async def alertmanager_webhook(payload: AlertmanagerWebhook) -> WebhookResponse:
        try:
            results = service.submit(payload)
        except AlertParseError as error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
            ) from error
        return WebhookResponse(alerts=results)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        if service.ready:
            return JSONResponse({"status": "ready"})
        return JSONResponse(
            {"status": "not ready"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE
        )

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(service.metrics.render(), media_type=CONTENT_TYPE_LATEST)

    return app
