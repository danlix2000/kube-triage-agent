"""Tests for the Helm chart, rendered offline with helm template.

The tests are skipped when helm is not installed. They never contact a cluster.
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from kube_triage_agent.agent.subject import PLANNED_ALERTS

REPO = Path(__file__).resolve().parent.parent
CHART = REPO / "deploy" / "helm" / "kube-triage-agent"
KIND_VALUES = REPO / "deploy" / "kind" / "agent-values.yaml"
AWS_VALUES = CHART / "values-aws.yaml"
EXISTING_CLUSTER_VALUES = REPO / "examples" / "values-existing-cluster.yaml"
DEMO_RULES = REPO / "deploy" / "monitoring" / "alert-rules.yaml"
# The resource types of the Prometheus Operator that the chart can create.
OPERATOR_APIS = (
    "monitoring.coreos.com/v1/ServiceMonitor",
    "monitoring.coreos.com/v1/PrometheusRule",
    "monitoring.coreos.com/v1alpha1/AlertmanagerConfig",
)
READ_VERBS = ["get", "list", "watch"]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def helm_template(*args: str, monitor_api: bool = True) -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", "kube-triage-agent", str(CHART), "--namespace", "kube-triage"]
    if monitor_api:
        for api in OPERATOR_APIS:
            command += ["--api-versions", api]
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
            "resources": [
                "pods",
                "pods/log",
                "events",
                "nodes",
                "persistentvolumeclaims",
                "services",
            ],
            "verbs": READ_VERBS,
        },
        {
            "apiGroups": ["apps"],
            "resources": ["replicasets", "deployments", "statefulsets", "daemonsets"],
            "verbs": READ_VERBS,
        },
        {"apiGroups": ["batch"], "resources": ["jobs", "cronjobs"], "verbs": READ_VERBS},
        {
            "apiGroups": ["autoscaling"],
            "resources": ["horizontalpodautoscalers"],
            "verbs": READ_VERBS,
        },
        {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": READ_VERBS},
        {"apiGroups": ["storage.k8s.io"], "resources": ["storageclasses"], "verbs": READ_VERBS},
    ]


def test_cluster_role_covers_every_api_that_the_tools_read() -> None:
    rules = render()["ClusterRole"]["rules"]
    granted = {
        (group, resource)
        for rule in rules
        for group in rule["apiGroups"]
        for resource in rule["resources"]
    }

    # The API group and resource behind each client method that the tools call.
    needed = {
        ("", "pods"),
        ("", "pods/log"),
        ("", "events"),
        ("", "nodes"),
        ("", "persistentvolumeclaims"),
        ("", "services"),
        ("apps", "replicasets"),
        ("apps", "deployments"),
        ("apps", "statefulsets"),
        ("apps", "daemonsets"),
        ("batch", "jobs"),
        ("batch", "cronjobs"),
        ("autoscaling", "horizontalpodautoscalers"),
        ("discovery.k8s.io", "endpointslices"),
        ("storage.k8s.io", "storageclasses"),
    }
    assert needed == granted
    assert all(rule["verbs"] == READ_VERBS for rule in rules)


def test_rbac_check_covers_every_resource_of_the_cluster_role() -> None:
    script = (REPO / "scripts" / "rbac_check.sh").read_text(encoding="utf-8")
    reads, _, rest = script.partition("Secrets and ConfigMaps")
    _, _, writes = rest.partition("Changes to resources")

    for rule in render()["ClusterRole"]["rules"]:
        group = rule["apiGroups"][0]
        for resource in rule["resources"]:
            name = resource.split("/")[0] + (f".{group}" if group else "")
            assert re.search(rf"(?<![\w.]){re.escape(name)}(?![\w.])", reads), name
            assert re.search(rf"(?<![\w.]){re.escape(name)}(?![\w.])", writes), name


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


def rules_by_alert(manifests: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups = manifests["PrometheusRule"]["spec"]["groups"]
    assert [group["name"] for group in groups] == ["kube-triage-agent"]
    return {rule["alert"]: rule for rule in groups[0]["rules"]}


def normalized(expr: str) -> str:
    return " ".join(expr.split())


def write_values(tmp_path: Path, text: str) -> str:
    path = tmp_path / "values.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_prometheus_rule_has_production_durations_and_routes_to_the_agent() -> None:
    rules = rules_by_alert(render("--set", "prometheusRule.enabled=true"))

    assert {name: rule["for"] for name, rule in rules.items()} == {
        "ContainerCrashLooping": "5m",
        "ContainerOOMKilled": "2m",
        "ContainerImagePullFailing": "10m",
        "PodNotReady": "15m",
        "PersistentVolumeClaimPending": "15m",
        "JobFailed": "5m",
        "HorizontalPodAutoscalerMaxedOut": "15m",
        "ServiceWithoutReadyEndpoints": "5m",
        "NodeNotReady": "10m",
        "NodeUnderPressure": "10m",
    }
    assert set(rules) <= PLANNED_ALERTS
    for rule in rules.values():
        assert rule["labels"]["triage"] == "enabled"
    crash_loop = normalized(rules["ContainerCrashLooping"]["expr"])
    assert 'kube_pod_container_status_restarts_total{namespace!~"kube-system"}[10m]' in crash_loop
    assert 'waiting_reason{namespace!~"kube-system", reason="CrashLoopBackOff"}' in crash_loop
    assert "more than 10m" in rules["ContainerImagePullFailing"]["annotations"]["description"]


# The labels that each rule keeps, which name the object of the alert for the agent.
RULE_LABELS = {
    "ContainerCrashLooping": ["namespace", "pod", "container"],
    "ContainerOOMKilled": ["namespace", "pod", "container"],
    "ContainerImagePullFailing": ["namespace", "pod", "container"],
    "PodNotReady": ["namespace", "pod", "container"],
    "PersistentVolumeClaimPending": ["namespace", "persistentvolumeclaim"],
    "JobFailed": ["namespace", "job_name"],
    "HorizontalPodAutoscalerMaxedOut": ["namespace", "horizontalpodautoscaler"],
    "ServiceWithoutReadyEndpoints": ["namespace", "service"],
    "NodeNotReady": ["node"],
    "NodeUnderPressure": ["node", "condition"],
}


def test_every_rule_keeps_the_labels_of_its_object_and_drops_the_exporter_labels() -> None:
    rules = rules_by_alert(render("--set", "prometheusRule.enabled=true"))

    assert set(rules) == set(RULE_LABELS)
    for name, rule in rules.items():
        grouping = re.findall(r"max by \(([^)]*)\)", rule["expr"])[0]
        assert [label.strip() for label in grouping.split(",")] == RULE_LABELS[name], name
        annotations = rule["annotations"]["summary"] + rule["annotations"]["description"]
        for label in RULE_LABELS[name]:
            assert f"$labels.{label}" in annotations, (name, label)


def test_node_rules_ignore_the_namespace_matcher() -> None:
    rules = rules_by_alert(
        render(
            "--set",
            "prometheusRule.enabled=true",
            "--set-string",
            'prometheusRule.namespaceMatcher=namespace=~"payments"',
        )
    )

    for name, rule in rules.items():
        matched = 'namespace=~"payments"' in rule["expr"]
        assert matched is not name.startswith("Node"), name


def test_prometheus_rule_expressions_match_the_demo_rules(tmp_path: Path) -> None:
    demo = yaml.safe_load(DEMO_RULES.read_text(encoding="utf-8"))
    demo_rules = {rule["alert"]: rule for rule in demo["spec"]["groups"][0]["rules"]}
    values = write_values(
        tmp_path,
        """
prometheusRule:
  enabled: true
  namespaceMatcher: 'namespace!~"kube-system|monitoring"'
  for:
    crashLooping: 1m
    oomKilled: 1m
    imagePullFailing: 1m
    podNotReady: 1m
    claimPending: 1m
    jobFailed: 1m
    autoscalerMaxedOut: 1m
    serviceWithoutEndpoints: 1m
    nodeNotReady: 1m
    nodePressure: 1m
""",
    )

    rules = rules_by_alert(render("--values", values))

    assert list(rules) == list(demo_rules)
    for name, rule in rules.items():
        assert normalized(rule["expr"]) == normalized(demo_rules[name]["expr"])
        assert rule["for"] == demo_rules[name]["for"]
        assert rule["labels"] == demo_rules[name]["labels"]


def test_prometheus_rule_without_a_namespace_matcher_keeps_valid_selectors() -> None:
    rules = rules_by_alert(
        render("--set", "prometheusRule.enabled=true", "--set", "prometheusRule.namespaceMatcher=")
    )

    expressions = [normalized(rule["expr"]) for rule in rules.values()]
    assert all("{," not in expr and ", }" not in expr for expr in expressions)
    assert all("namespace!~" not in expr for expr in expressions)
    assert 'waiting_reason{reason="CrashLoopBackOff"}' in expressions[0]
    assert "kube_pod_container_status_restarts_total{}[10m]" in expressions[0]


def test_prometheus_rule_carries_the_labels_that_the_rule_selector_needs() -> None:
    manifests = render(
        "--set",
        "prometheusRule.enabled=true",
        "--set",
        "prometheusRule.labels.release=kube-prometheus-stack",
        "--set",
        "prometheusRule.for.crashLooping=15m",
    )

    assert manifests["PrometheusRule"]["metadata"]["labels"]["release"] == "kube-prometheus-stack"
    assert rules_by_alert(manifests)["ContainerCrashLooping"]["for"] == "15m"


def test_alertmanager_config_routes_triage_alerts_to_the_service_of_the_agent() -> None:
    manifests = render("--set", "alertmanagerConfig.enabled=true")

    config = manifests["AlertmanagerConfig"]
    assert config["metadata"]["namespace"] == "kube-triage"
    route = config["spec"]["route"]
    assert route["receiver"] == "kube-triage-agent"
    assert route["matchers"] == [{"name": "triage", "value": "enabled", "matchType": "="}]
    assert route["groupBy"] == ["alertname", "namespace", "pod"]
    assert (route["groupWait"], route["groupInterval"], route["repeatInterval"]) == (
        "10s",
        "1m",
        "1h",
    )
    webhook = config["spec"]["receivers"][0]["webhookConfigs"][0]
    assert webhook == {
        "url": "http://kube-triage-agent.kube-triage.svc:8080/webhook/alertmanager",
        "sendResolved": True,
    }


def test_alertmanager_config_namespace_labels_matchers_and_token(tmp_path: Path) -> None:
    values = write_values(
        tmp_path,
        """
alertmanagerConfig:
  enabled: true
  namespace: monitoring
  labels:
    release: kube-prometheus-stack
  matchers:
    - name: triage
      value: enabled
    - name: namespace
      value: payments|orders
      matchType: "=~"
  bearerTokenSecret:
    name: kube-triage-webhook
""",
    )

    config = render("--values", values)["AlertmanagerConfig"]

    assert config["metadata"]["namespace"] == "monitoring"
    assert config["metadata"]["labels"]["release"] == "kube-prometheus-stack"
    assert config["spec"]["route"]["matchers"][1] == {
        "name": "namespace",
        "value": "payments|orders",
        "matchType": "=~",
    }
    webhook = config["spec"]["receivers"][0]["webhookConfigs"][0]
    assert webhook["httpConfig"]["authorization"] == {
        "type": "Bearer",
        "credentials": {"name": "kube-triage-webhook", "key": "token"},
    }


@pytest.mark.parametrize(
    ("setting", "resource"),
    [
        ("prometheusRule.enabled=true", "PrometheusRule"),
        ("alertmanagerConfig.enabled=true", "AlertmanagerConfig"),
    ],
)
def test_operator_resources_require_their_resource_types(setting: str, resource: str) -> None:
    result = helm_template(
        "--set", setting, "--set", "serviceMonitor.enabled=false", monitor_api=False
    )

    assert result.returncode != 0
    assert f"no {resource} resource type" in result.stderr


@pytest.mark.parametrize(
    "setting",
    [
        "prometheusRule.for.crashLooping=five minutes",
        "alertmanagerConfig.repeatInterval=1 hour",
        "alertmanagerConfig.matchers[0].matchType===",
        "prometheusRule.severity=critical",
    ],
)
def test_the_values_schema_rejects_invalid_rule_and_route_settings(setting: str) -> None:
    result = helm_template("--set-string", setting)

    assert result.returncode != 0


def test_example_values_for_an_existing_cluster_render_every_operator_resource() -> None:
    manifests = render("--values", str(EXISTING_CLUSTER_VALUES))

    assert {"ServiceMonitor", "PrometheusRule", "AlertmanagerConfig"} <= set(manifests)
    for kind in ("ServiceMonitor", "PrometheusRule", "AlertmanagerConfig"):
        assert manifests[kind]["metadata"]["labels"]["release"] == "kube-prometheus-stack"
    assert manifests["AlertmanagerConfig"]["metadata"]["namespace"] == "monitoring"


def test_time_limits_default_to_the_provider_and_can_be_set() -> None:
    default = environment(render())
    explicit = environment(
        render("--set", "llm.timeoutSeconds=1200", "--set", "config.agentTimeoutSeconds=1500")
    )

    assert "LLM_TIMEOUT_SECONDS" not in default
    assert "KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS" not in default
    assert explicit["LLM_TIMEOUT_SECONDS"] == "1200"
    assert explicit["KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS"] == "1500"
