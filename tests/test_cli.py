"""Smoke tests for the kube-triage command line interface."""

import pytest
from typer.testing import CliRunner

from kube_triage_agent import __version__
from kube_triage_agent.cli import app


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_cli_prints_version(args: list[str]) -> None:
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0
    assert result.output.strip() == f"kube-triage {__version__}"
