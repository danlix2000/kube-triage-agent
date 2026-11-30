"""Consistency tests for the AWS deployment.

The Terraform configuration, the Helm values for AWS, and the deployment script name the
same region, model, namespace, and service account in different files. EKS Pod Identity
and the IAM policy only work when they agree, so these tests read the files and compare
them. They never contact AWS.
"""

import re
from pathlib import Path
from typing import Any

import yaml

from kube_triage_agent.llm.settings import DEFAULT_MODELS, LLMProviderName

ROOT = Path(__file__).resolve().parent.parent
TERRAFORM = ROOT / "deploy" / "aws" / "terraform"
AWS_VALUES = ROOT / "deploy" / "helm" / "kube-triage-agent" / "values-aws.yaml"
LIB_SH = ROOT / "scripts" / "lib.sh"
AWS_SH = ROOT / "scripts" / "aws.sh"


def terraform_default(name: str) -> str:
    """Return the string default of a Terraform variable in variables.tf."""
    text = (TERRAFORM / "variables.tf").read_text()
    block = re.search(rf'variable "{name}" \{{(.*?)\n\}}', text, re.DOTALL)
    assert block is not None, f"variable {name} is not defined"
    default = re.search(r'^\s*default\s*=\s*"([^"]*)"', block.group(1), re.MULTILINE)
    assert default is not None, f"variable {name} has no string default"
    return default.group(1)


def terraform_local(name: str) -> str:
    """Return the string value of a Terraform local in main.tf."""
    text = (TERRAFORM / "main.tf").read_text()
    match = re.search(rf'^\s*{name}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    assert match is not None, f"local {name} is not defined"
    return match.group(1)


def shell_constant(path: Path, name: str) -> str:
    """Return the value of a NAME="value" assignment in a shell script."""
    match = re.search(rf'^{name}="([^"$]*)"', path.read_text(), re.MULTILINE)
    assert match is not None, f"{name} is not set in {path.name}"
    return match.group(1)


def aws_values() -> dict[str, Any]:
    values: dict[str, Any] = yaml.safe_load(AWS_VALUES.read_text())
    return values


def test_helm_values_match_the_terraform_defaults() -> None:
    llm = aws_values()["llm"]

    assert llm["provider"] == "bedrock"
    assert llm["region"] == terraform_default("region")
    assert llm["model"] == terraform_default("bedrock_inference_profile_id")


def test_application_default_matches_the_aws_deployment() -> None:
    profile = terraform_default("bedrock_inference_profile_id")

    assert DEFAULT_MODELS[LLMProviderName.BEDROCK] == profile
    assert aws_values()["llm"]["model"] == profile


def test_inference_profile_routes_to_the_allowed_model() -> None:
    profile = terraform_default("bedrock_inference_profile_id")
    model = terraform_default("bedrock_model_id")

    assert profile.endswith(f".{model}")


def test_pod_identity_targets_the_release_that_the_script_installs() -> None:
    assert terraform_local("agent_namespace") == shell_constant(LIB_SH, "AGENT_NAMESPACE")
    # The chart names the service account after the release.
    assert terraform_local("agent_service_account") == shell_constant(LIB_SH, "AGENT_RELEASE")


def test_kubeconfig_alias_matches_the_script() -> None:
    outputs = (TERRAFORM / "outputs.tf").read_text()
    context = shell_constant(AWS_SH, "AWS_CONTEXT")

    assert f"--alias {context}" in outputs


def test_availability_zones_default_to_the_default_region() -> None:
    text = (TERRAFORM / "variables.tf").read_text()
    zones = re.search(r'variable "availability_zones" \{.*?default\s*=\s*\[(.*?)\]', text, re.S)
    assert zones is not None
    region = terraform_default("region")

    names = re.findall(r'"([^"]+)"', zones.group(1))
    assert len(names) == 2
    assert all(name.startswith(region) for name in names)
