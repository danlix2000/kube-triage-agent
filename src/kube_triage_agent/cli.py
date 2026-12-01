"""Command line interface for kube-triage-agent."""

import logging
from datetime import timedelta
from typing import Annotated, Any

import typer
import uvicorn
from pydantic import ValidationError

from kube_triage_agent import __version__
from kube_triage_agent.agent import (
    AgentConfig,
    AlertParseError,
    TriageAgent,
    format_report_text,
    manual_alert,
)
from kube_triage_agent.agent.alert import manual_target
from kube_triage_agent.config import Settings
from kube_triage_agent.evidence import gather_pod_evidence
from kube_triage_agent.k8s import K8sClients, KubeConfigError, load_clients
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES, MAX_TAIL_LINES
from kube_triage_agent.llm import LLM, LLMConfigError, LLMSettings, create_llm
from kube_triage_agent.llm.settings import default_timeout_seconds
from kube_triage_agent.logs import configure_json_logging
from kube_triage_agent.notify import NotifierConfigError, NotifierSettings, create_notifiers
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.server import InvestigationService, ServerSettings, create_app
from kube_triage_agent.tool_output import render_tool_output

app = typer.Typer(
    name="kube-triage",
    help="Investigate Prometheus Alertmanager alerts with read-only Kubernetes tools.",
    no_args_is_help=True,
    add_completion=False,
)

NamespaceOption = Annotated[str, typer.Option("--namespace", "-n", help="Namespace of the pod.")]
PodOption = Annotated[str, typer.Option("--pod", "-p", help="Name of the pod.")]
ContextOption = Annotated[
    str | None,
    typer.Option(help="Kubeconfig context. Overrides KUBE_TRIAGE_KUBE_CONTEXT."),
]
PrometheusOption = Annotated[
    str | None,
    typer.Option(help="Prometheus base URL. Overrides KUBE_TRIAGE_PROMETHEUS_URL."),
]


def _print_version() -> None:
    typer.echo(f"kube-triage {__version__}")


def _version_callback(value: bool) -> None:
    if value:
        _print_version()
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Print the version and exit.",
        ),
    ] = False,
) -> None:
    """Investigate Prometheus Alertmanager alerts with read-only Kubernetes tools."""


@app.command("version")
def version_command() -> None:
    """Print the version."""
    _print_version()


def _settings(context: str | None, prometheus_url: str | None) -> Settings:
    overrides: dict[str, Any] = {"kube_context": context, "prometheus_url": prometheus_url}
    try:
        return Settings(**{key: value for key, value in overrides.items() if value})
    except ValidationError as error:
        typer.echo(f"Invalid configuration: {error}", err=True)
        raise typer.Exit(code=2) from error


def _clients(settings: Settings) -> K8sClients:
    try:
        return load_clients(settings)
    except KubeConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error


def _prometheus(settings: Settings) -> PrometheusClient | None:
    if not settings.prometheus_url:
        return None
    return PrometheusClient(settings.prometheus_url, timeout=settings.prometheus_timeout_seconds)


def _llm() -> tuple[LLMSettings, LLM]:
    try:
        llm_settings = LLMSettings()
        return llm_settings, create_llm(llm_settings)
    except (ValidationError, LLMConfigError) as error:
        typer.echo(f"Invalid LLM configuration: {error}", err=True)
        raise typer.Exit(code=2) from error


def _agent(
    settings: Settings,
    llm_settings: LLMSettings,
    llm: LLM,
    clients: K8sClients,
    prometheus: PrometheusClient | None,
) -> TriageAgent:
    return TriageAgent(
        llm,
        clients,
        prometheus=prometheus,
        config=AgentConfig(
            max_iterations=settings.agent_max_iterations,
            time_budget_seconds=settings.agent_timeout_seconds
            or default_timeout_seconds(llm_settings.provider),
            llm_timeout_seconds=llm_settings.request_timeout_seconds(),
            max_tool_output_chars=settings.max_tool_output_chars,
            max_transcript_chars=llm_settings.max_conversation_chars(),
        ),
    )


@app.command()
def inspect(
    namespace: NamespaceOption,
    pod: PodOption,
    container: Annotated[
        str | None,
        typer.Option("--container", "-c", help="Only fetch logs of this container."),
    ] = None,
    tail_lines: Annotated[
        int,
        typer.Option(min=1, max=MAX_TAIL_LINES, help="Number of log lines to fetch."),
    ] = DEFAULT_TAIL_LINES,
    since_minutes: Annotated[
        int,
        typer.Option(min=1, help="Time window for namespace events, in minutes."),
    ] = 30,
    context: ContextOption = None,
    prometheus_url: PrometheusOption = None,
) -> None:
    """Print the evidence the agent gathers about a pod, redacted and truncated."""
    settings = _settings(context, prometheus_url)
    clients = _clients(settings)
    prometheus = _prometheus(settings)
    try:
        items = gather_pod_evidence(
            clients,
            namespace,
            pod,
            container=container,
            tail_lines=tail_lines,
            events_window=timedelta(minutes=since_minutes),
            prometheus=prometheus,
            max_chars=settings.max_tool_output_chars,
        )
    finally:
        if prometheus is not None:
            prometheus.close()

    for item in items:
        typer.echo(f"== {item.title} ==")
        typer.echo(
            render_tool_output(item.result, max_chars=settings.max_tool_output_chars, indent=2)
        )
        typer.echo("")


def _parse_labels(values: list[str] | None) -> dict[str, str]:
    """Parse KEY=VALUE options into alert labels."""
    labels: dict[str, str] = {}
    for value in values or []:
        key, separator, label = value.partition("=")
        if not (separator and key.strip() and label.strip()):
            typer.echo(
                f"Invalid label {value!r}. Use KEY=VALUE, such as job_name=backup.", err=True
            )
            raise typer.Exit(code=2)
        labels[key.strip()] = label.strip()
    return labels


@app.command()
def investigate(
    namespace: Annotated[
        str | None,
        typer.Option("--namespace", "-n", help="Namespace of the pod or of the labeled object."),
    ] = None,
    pod: Annotated[str | None, typer.Option("--pod", "-p", help="Name of the pod.")] = None,
    label: Annotated[
        list[str] | None,
        typer.Option(
            "--label",
            "-l",
            help="An alert label as KEY=VALUE that names another object to investigate "
            "instead of a pod, such as job_name=backup, persistentvolumeclaim=data, "
            "service=web, or node=worker-1. Repeat it for several labels.",
        ),
    ] = None,
    container: Annotated[
        str | None,
        typer.Option("--container", "-c", help="Container to focus on."),
    ] = None,
    alert_name: Annotated[
        str,
        typer.Option(
            help="Alert name that selects the evidence to gather, such as ContainerOOMKilled."
        ),
    ] = "ManualInvestigation",
    context: ContextOption = None,
    prometheus_url: PrometheusOption = None,
    output_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Log the progress of the agent.")
    ] = False,
) -> None:
    """Run the triage agent on a pod, or on the object that labels name, and print its report."""
    labels = _parse_labels(label)
    try:
        alert = manual_alert(
            namespace, pod, container=container, alert_name=alert_name, labels=labels
        )
    except AlertParseError as error:
        typer.echo(f"Invalid alert: {error}", err=True)
        raise typer.Exit(code=2) from error
    if verbose:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = _settings(context, prometheus_url)
    llm_settings, llm = _llm()
    prometheus = _prometheus(settings)
    agent = _agent(settings, llm_settings, llm, _clients(settings), prometheus)
    target = manual_target(namespace, pod, labels)
    typer.echo(f"Investigating {target} with {llm.description}.", err=True)
    try:
        report = agent.run(alert)
    finally:
        if prometheus is not None:
            prometheus.close()
    typer.echo(report.model_dump_json(indent=2) if output_json else format_report_text(report))


@app.command()
def serve() -> None:
    """Run the Alertmanager webhook server and notify about each investigation.

    The server listens on KUBE_TRIAGE_SERVER_HOST and KUBE_TRIAGE_SERVER_PORT and logs
    JSON lines to stderr. The console notifier prints reports to stdout.
    """
    settings = _settings(None, None)
    try:
        server_settings = ServerSettings()
        notifiers = create_notifiers(NotifierSettings())
    except (ValidationError, NotifierConfigError) as error:
        typer.echo(f"Invalid server configuration: {error}", err=True)
        raise typer.Exit(code=2) from error
    llm_settings, llm = _llm()
    clients = _clients(settings)
    prometheus = _prometheus(settings)
    agent = _agent(settings, llm_settings, llm, clients, prometheus)
    service = InvestigationService(
        agent.run,
        notifiers,
        cooldown_seconds=settings.dedup_cooldown_minutes * 60,
        concurrency=settings.max_concurrent_investigations,
    )
    token = server_settings.webhook_token
    application = create_app(service, webhook_token=token.get_secret_value() if token else None)

    configure_json_logging()
    logging.getLogger(__name__).info(
        "Starting the webhook server",
        extra={
            "host": settings.server_host,
            "port": settings.server_port,
            "llm": llm.description,
            "bearer_auth": "enabled" if token else "disabled",
        },
    )
    try:
        uvicorn.run(
            application, host=settings.server_host, port=settings.server_port, log_config=None
        )
    finally:
        if prometheus is not None:
            prometheus.close()
