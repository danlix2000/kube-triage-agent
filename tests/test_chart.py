"""Tests for the Helm chart, rendered offline with helm template.

The tests are skipped when helm is not installed. They never contact a cluster.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parent.parent / "deploy" / "helm" / "kube-triage-agent"
KIND_VALUES = CHART.parent.parent / "kind" / "agent-values.yaml"
AWS_VALUES = CHART / "values-aws.yaml"
SERVICE_MONITOR_API = "monitoring.coreos.com/v1/ServiceMonitor"
READ_VERBS = ["get", "list", "watch"]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def helm_template(*args: str, monitor_api: bool = True) -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", "kube-triage-agent", str(CHART), "--namespace", "kube-triage"]
    if monitor_api:
        command += ["--api-versions", SERVICE_MONITOR_API]
    return subprocess.run([*command, *args], capture_output=True, text=True, check=False)


def render(*args: str, monitor_api: bool = True) -> dict[str, dict[str, Any]]:
    """Render the chart and return the manifests by kind."""
    result = helm_template(*args, monitor_api=monitor_api)
    assert result.returncode == 0, result.stderr
    manifests = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    by_kind = {doc["kind"]: doc for doc in manifests}
    assert len(by_kind) == len(manifests), "each kind is rendered once"
    return by_kind


def container(manifests: dict[str, dict[str, Any]]) -> dict[str, Any]:
    containers: list[dict[str, Any]] = manifests["Deployment"]["spec"]["template"]["spec"][
        "containers"
    ]
    assert len(containers) == 1
    return containers[0]


def environment(manifests: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {item["name"]: item["value"] for item in container(manifests)["env"]}


def test_default_render_contains_the_expected_resources() -> None:
    manifests = render()

    assert set(manifests) == {
        "ServiceAccount",
        "ClusterRole",
        "ClusterRoleBinding",
        "Service",
        "Deployment",
        "ServiceMonitor",
    }
    assert manifests["Service"]["spec"]["ports"][0]["port"] == 8080
    assert manifests["ServiceMonitor"]["spec"]["endpoints"][0]["path"] == "/metrics"


def test_deployment_is_hardened() -> None:
    manifests = render()

    pod = manifests["Deployment"]["spec"]["template"]["spec"]
    agent = container(manifests)
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    security = agent["securityContext"]
    assert security["runAsNonRoot"] is True
    assert security["readOnlyRootFilesystem"] is True
    assert security["allowPrivilegeEscalation"] is False
    assert security["capabilities"] == {"drop": ["ALL"]}
    assert security["seccompProfile"] == {"type": "RuntimeDefault"}
    assert set(agent["resources"]) == {"requests", "limits"}
    assert agent["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert agent["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert agent["volumeMounts"] == [{"name": "tmp", "mountPath": "/tmp"}]


def test_cluster_role_only_reads_and_never_includes_secrets_or_configmaps() -> None:
    rules = render()["ClusterRole"]["rules"]

    assert rules == [
        {
            "apiGroups": [""],
            "resources": ["pods", "pods/log", "events", "nodes"],
            "verbs": READ_VERBS,
        },
        {
            "apiGroups": ["apps"],
            "resources": ["replicasets", "deployments", "statefulsets", "daemonsets"],
            "verbs": READ_VERBS,
        },
    ]


def test_configmap_read_access_is_opt_in() -> None:
    rules = render("--set", "rbac.readConfigMaps=true")["ClusterRole"]["rules"]

    assert rules[-1] == {"apiGroups": [""], "resources": ["configmaps"], "verbs": READ_VERBS}
    assert all("secrets" not in rule["resources"] for rule in rules)


def test_settings_become_environment_variables_and_empty_values_are_left_out() -> None:
    manifests = render(
        "--values",
        str(KIND_VALUES),
        "--set-string",
        "llm.baseUrl=http://172.18.0.1:11434",
        "--set",
        "config.maxToolOutputChars=1000000",
    )

    env = environment(manifests)
    assert env["KUBE_TRIAGE_KUBE_CONFIG_MODE"] == "in_cluster"
    assert env["KUBE_TRIAGE_SERVER_HOST"] == "0.0.0.0"
    assert env["KUBE_TRIAGE_PROMETHEUS_URL"] == (
        "http://kube-prometheus-stack-prometheus.monitoring.svc:9090"
    )
    assert env["KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS"] == "1000000"
    assert env["LLM_BASE_URL"] == "http://172.18.0.1:11434"
    assert env["LLM_THINKING"] == "false"
    assert env["NOTIFIERS"] == "console"
    for unset in ("LLM_MODEL", "LLM_REGION", "LLM_TEMPERATURE", "LLM_MAX_TOKENS"):
        assert unset not in env
    assert container(manifests)["imagePullPolicy"] == "Never"


def test_sensitive_values_come_only_from_an_existing_secret() -> None:
    without = render()
    with_secret = render("--set", "existingSecret=kube-triage-agent-secrets")

    assert "envFrom" not in container(without)
    assert container(with_secret)["envFrom"] == [
        {"secretRef": {"name": "kube-triage-agent-secrets"}}
    ]


@pytest.mark.parametrize(
    "setting",
    [
        "config.slackWebhookUrl=https://hooks.slack.com/services/x",
        "config.webhookToken=s3cr3t",
        "llm.apiKey=s3cr3t",
        "slackWebhookUrl=https://hooks.slack.com/services/x",
    ],
)
def test_the_values_schema_rejects_sensitive_values(setting: str) -> None:
    result = helm_template("--set", setting)

    assert result.returncode != 0
    assert "additional properties" in result.stderr.lower()


def test_service_monitor_requires_the_prometheus_operator() -> None:
    result = helm_template(monitor_api=False)
    disabled = render("--set", "serviceMonitor.enabled=false", monitor_api=False)

    assert result.returncode != 0
    assert "no ServiceMonitor resource type" in result.stderr
    assert "ServiceMonitor" not in disabled


def test_network_policy_is_optional() -> None:
    manifests = render(
        "--set",
        "networkPolicy.enabled=true",
        "--set",
        "networkPolicy.egress.enabled=true",
    )

    policy = manifests["NetworkPolicy"]["spec"]
    assert policy["policyTypes"] == ["Ingress", "Egress"]
    assert policy["ingress"][0]["ports"] == [{"port": "http", "protocol": "TCP"}]
    assert policy["ingress"][0]["from"][0]["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "monitoring"
    }
    assert policy["egress"][0]["ports"][0] == {"port": 53, "protocol": "UDP"}
    assert "NetworkPolicy" not in render()


def test_aws_values_use_bedrock_without_keys_or_load_balancers() -> None:
    manifests = render("--values", str(AWS_VALUES))

    env = environment(manifests)
    assert env["LLM_PROVIDER"] == "bedrock"
    assert env["LLM_REGION"] == "us-east-1"
    assert env["LLM_MODEL"] == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert env["KUBE_TRIAGE_PROMETHEUS_URL"] == (
        "http://kube-prometheus-stack-prometheus.monitoring.svc:9090"
    )
    assert "LLM_BASE_URL" not in env
    assert "envFrom" not in container(manifests)
    assert manifests["Service"]["spec"]["type"] == "ClusterIP"
    # EKS Pod Identity gives AWS credentials to this service account in this namespace.
    pod = manifests["Deployment"]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == manifests["ServiceAccount"]["metadata"]["name"]
    assert manifests["ServiceAccount"]["metadata"]["name"] == "kube-triage-agent"
