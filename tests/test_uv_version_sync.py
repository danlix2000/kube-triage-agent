"""Keeps the uv version of the container image and of the GitHub workflows in sync.

Dependabot updates the uv image in the Dockerfile, but not the version input of the
setup-uv steps in the workflows. This test fails until both name the same version.
"""

import re
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO / "Dockerfile"
WORKFLOWS = REPO / ".github" / "workflows"
UV_IMAGE = re.compile(r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<version>\S+)", re.MULTILINE)
SETUP_UV = "astral-sh/setup-uv@"


def dockerfile_uv_version() -> str:
    matches = UV_IMAGE.findall(DOCKERFILE.read_text(encoding="utf-8"))
    assert len(matches) == 1, (
        f"expected one ghcr.io/astral-sh/uv image in the Dockerfile, found {matches}"
    )
    return str(matches[0])


def setup_uv_versions() -> dict[str, str | None]:
    """Map each setup-uv step, named by workflow, job, and step, to its version input."""
    versions: dict[str, str | None] = {}
    for workflow in sorted(WORKFLOWS.glob("*.y*ml")):
        data: dict[str, Any] = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        for job_id, job in data.get("jobs", {}).items():
            for index, step in enumerate(job.get("steps", [])):
                if not str(step.get("uses", "")).startswith(SETUP_UV):
                    continue
                version = step.get("with", {}).get("version")
                name = step.get("name", f"step {index + 1}")
                location = f"{workflow.relative_to(REPO)}, job {job_id}, {name}"
                versions[location] = None if version is None else str(version)
    return versions


def test_workflows_install_the_uv_version_of_the_dockerfile() -> None:
    expected = dockerfile_uv_version()
    versions = setup_uv_versions()

    assert versions, f"no {SETUP_UV} step found in {WORKFLOWS.relative_to(REPO)}"
    mismatches = [
        f"{location}: version {version!r}"
        for location, version in versions.items()
        if version != expected
    ]
    assert not mismatches, (
        f"The Dockerfile uses uv {expected}, but these setup-uv steps differ. "
        "Set their version input to the same version.\n" + "\n".join(mismatches)
    )
