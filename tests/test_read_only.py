"""Static checks that the agent never writes to the Kubernetes API or reads Secrets.

Only the evaluation harness changes the cluster. It applies and deletes its scenarios with
kubectl and the credentials of the person who runs it, never with the clients of the agent.
"""

import re
from pathlib import Path

import pytest

SOURCE_DIR = Path(__file__).resolve().parent.parent / "src" / "kube_triage_agent"
SOURCES = sorted(SOURCE_DIR.rglob("*.py"))

# Client method names that change cluster state, open exec or port-forward sessions, or
# read Secrets.
FORBIDDEN_CALLS = re.compile(
    r"\.(?:create|patch|replace|delete|connect)_\w+\s*\("
    r"|\.(?:read|list)_\w*secret\w*\s*\("
    r"|\.list_secret_for_all_namespaces\s*\("
)


# An import of subprocess, which runs external commands such as kubectl.
RUNS_COMMANDS = re.compile(r"^\s*(?:import\s+subprocess|from\s+subprocess\s+import)\b", re.M)
COMMAND_RUNNERS = {"evaluation/cluster.py"}


def test_sources_exist() -> None:
    assert SOURCES


def test_only_the_evaluation_harness_runs_commands() -> None:
    runners = {
        path.relative_to(SOURCE_DIR).as_posix()
        for path in SOURCES
        if RUNS_COMMANDS.search(path.read_text(encoding="utf-8"))
    }

    assert runners == COMMAND_RUNNERS


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.relative_to(SOURCE_DIR).as_posix())
def test_source_calls_no_write_exec_or_secret_api(path: Path) -> None:
    matches = FORBIDDEN_CALLS.findall(path.read_text(encoding="utf-8"))
    assert not matches, f"{path.name} calls a forbidden Kubernetes API method: {matches}"


@pytest.mark.parametrize(
    "line",
    [
        "clients.core.delete_namespaced_pod(name, namespace)",
        "clients.apps.patch_namespaced_deployment(name, ns, body)",
        "core.read_namespaced_secret('db', 'demo')",
        "core.list_namespaced_secret('demo')",
        "core.connect_get_namespaced_pod_exec(name, ns)",
    ],
)
def test_forbidden_call_pattern_detects_unsafe_calls(line: str) -> None:
    assert FORBIDDEN_CALLS.search(line)
