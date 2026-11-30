"""Command line interface for kube-triage-agent."""

from datetime import timedelta
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from kube_triage_agent import __version__
from kube_triage_agent.config import Settings
from kube_triage_agent.evidence import gather_pod_evidence
from kube_triage_agent.k8s import KubeConfigError, load_clients
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES, MAX_TAIL_LINES
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.tool_output import render_tool_output

app = typer.Typer(
    name="kube-triage",
    help="Investigate Prometheus Alertmanager alerts with read-only Kubernetes tools.",
    no_args_is_help=True,
    add_completion=False,
)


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


@app.command()
def inspect(
    namespace: Annotated[str, typer.Option("--namespace", "-n", help="Namespace of the pod.")],
    pod: Annotated[str, typer.Option("--pod", "-p", help="Name of the pod.")],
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
    context: Annotated[
        str | None,
        typer.Option(help="Kubeconfig context. Overrides KUBE_TRIAGE_KUBE_CONTEXT."),
    ] = None,
    prometheus_url: Annotated[
        str | None,
        typer.Option(help="Prometheus base URL. Overrides KUBE_TRIAGE_PROMETHEUS_URL."),
    ] = None,
) -> None:
    """Print the evidence the agent gathers about a pod, redacted and truncated."""
    overrides: dict[str, Any] = {"kube_context": context, "prometheus_url": prometheus_url}
    try:
        settings = Settings(**{key: value for key, value in overrides.items() if value})
    except ValidationError as error:
        typer.echo(f"Invalid configuration: {error}", err=True)
        raise typer.Exit(code=2) from error

    try:
        clients = load_clients(settings)
    except KubeConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error

    prometheus = (
        PrometheusClient(settings.prometheus_url, timeout=settings.prometheus_timeout_seconds)
        if settings.prometheus_url
        else None
    )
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
