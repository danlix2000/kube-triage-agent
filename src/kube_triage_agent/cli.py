"""Command line interface for kube-triage-agent."""

from typing import Annotated

import typer

from kube_triage_agent import __version__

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
