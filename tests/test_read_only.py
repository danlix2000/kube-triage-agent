"""Static checks that the agent never writes to the Kubernetes API or reads Secrets."""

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


def test_sources_exist() -> None:
    assert SOURCES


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
