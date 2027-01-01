# Path D: existing Kubernetes cluster

This guide installs the agent with its Helm chart into a Kubernetes cluster that already runs Prometheus, kube-state-metrics, and Alertmanager, such as a cluster with the kube-prometheus-stack. The chart can also create the triage alert rules and the Alertmanager route, so that real failures in the cluster are investigated automatically.

Values that you must replace are written in capitals, such as `YOUR_CLUSTER_NAME`. The text next to each one explains how to find it. Every command runs against the current context of kubectl, so check it first, as [Prerequisites](#prerequisites) shows.

## What you get

- The agent in the `kube-triage` namespace, with a read-only service account that cannot read Secrets or change resources. It reads the other listed resources in every namespace, so [security.md](security.md#recommended-settings-for-a-shared-cluster) recommends settings for a cluster that several teams share. [deployment.md](deployment.md#rbac) lists every resource that it reads.
- Optionally, a PrometheusRule with the ten triage alert rules, labelled `triage: enabled`, for containers, volume claims, Jobs, autoscalers, Services, and nodes, with durations suited to production: for example, a crash loop must last 5 minutes, an image pull failure 10 minutes, and a pod that is not ready 15 minutes before its alert fires.
- Optionally, an AlertmanagerConfig that routes the triage alerts to the agent.
- Investigations of the standard alerts of the kube-prometheus-stack, such as `KubePodCrashLooping`, `KubePodNotReady`, and `KubeContainerWaiting` for pods, `KubeJobFailed` for Jobs, `KubeHpaMaxedOut` for autoscalers, `KubePersistentVolumeFillingUp` for volume claims, and `KubeNodeNotReady` for nodes, if you route them to the agent. Any other alert with a `namespace` and a `pod` label gets a generic investigation of the pod and its workload. [architecture.md](architecture.md#gather_evidence) lists the evidence for each alert.
- Reports in the log of the agent and, when you [enable it](#slack), in Slack.
- A model of your choice: Claude on Amazon Bedrock through EKS Pod Identity, the Anthropic API, or an Ollama endpoint that you already run.

**Shared guides:** [prerequisites.md](prerequisites.md) for the tools, [llm-providers.md](llm-providers.md#path-d-your-choice-of-model-in-an-existing-cluster) for the model, [notifications.md](notifications.md#path-d-the-agent-in-an-existing-cluster) for Slack, [configuration.md](configuration.md#path-d) for the settings, [deployment.md](deployment.md#path-d-an-existing-cluster) for the Helm chart and the webhook token, and [troubleshooting.md](troubleshooting.md#by-path) for problems.

## Prerequisites

| Requirement | Details |
| --- | --- |
| Kubernetes 1.29 or later | The minimum version of the chart |
| kubectl with access to the cluster | [prerequisites.md](prerequisites.md#kubectl) |
| Helm 3.8 or later | [prerequisites.md](prerequisites.md#helm) |
| cluster-admin rights, once | The chart creates a ClusterRole and a ClusterRoleBinding. Creating them needs an identity that may manage cluster-wide RBAC, usually cluster-admin, for the installation and for any upgrade that changes them. |
| Prometheus with kube-state-metrics | The triage rules use the metrics of kube-state-metrics for pods, PersistentVolumeClaims, Jobs, HorizontalPodAutoscalers, Services, EndpointSlices, and nodes. The kube-prometheus-stack collects all of them by default. The agent queries Prometheus for memory and restart metrics. |
| Alertmanager | Sends the alerts to the agent |
| Prometheus Operator, optional | Needed for the ServiceMonitor, the PrometheusRule, and the AlertmanagerConfig of the chart. Without it, [Other Prometheus setups](#other-prometheus-setups) shows the plain configuration. |
| Git, GNU Make, and Docker, to build the image | [prerequisites.md](prerequisites.md#git-and-gnu-make) and [prerequisites.md](prerequisites.md#docker) |
| AWS CLI, for Bedrock | [prerequisites.md](prerequisites.md#aws-cli-v2) |

Select the cluster and check your rights. `kubectl config get-contexts` lists the contexts of your kubeconfig:

```sh
kubectl config use-context YOUR_CONTEXT
kubectl auth can-i create clusterroles --all-namespaces
kubectl auth can-i create clusterrolebindings --all-namespaces
```

Both checks must print `yes`. Clone the repository, which contains the chart, the example values, and the Dockerfile, and run the remaining commands from its root:

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
```

## Compatibility

### kube-prometheus-stack

The kube-prometheus-stack runs the Prometheus Operator, kube-state-metrics, Prometheus, and Alertmanager, so the chart can configure everything. Three settings of the operator decide whether Prometheus and Alertmanager pick up the resources of the chart. Show them:

```sh
kubectl get prometheus --all-namespaces --output jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}: ruleSelector={.spec.ruleSelector} serviceMonitorSelector={.spec.serviceMonitorSelector}{"\n"}{end}'
kubectl get alertmanager --all-namespaces --output jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}: alertmanagerConfigSelector={.spec.alertmanagerConfigSelector} alertmanagerConfigNamespaceSelector={.spec.alertmanagerConfigNamespaceSelector} alertmanagerConfigMatcherStrategy={.spec.alertmanagerConfigMatcherStrategy}{"\n"}{end}'
```

**Rule and ServiceMonitor selectors.** With the default values of the kube-prometheus-stack, Prometheus selects only resources with the label `release` set to the name of the release, and the first command prints `{"matchLabels":{"release":"kube-prometheus-stack"}}`. Set `prometheusRule.labels.release` and `serviceMonitor.labels.release` to that name, as the [example values](#example-values-file) do. An empty selector, `{}`, selects every resource, and no label is needed.

**AlertmanagerConfig selectors.** An empty `alertmanagerConfigSelector`, `{}`, selects every AlertmanagerConfig. An empty `alertmanagerConfigNamespaceSelector` selects every namespace, while a missing one selects only the namespace of the Alertmanager. The defaults of the kube-prometheus-stack select every AlertmanagerConfig. If your selector has `matchLabels`, set the same labels in `alertmanagerConfig.labels`.

**AlertmanagerConfig matcher strategy.** The operator can add a matcher to the route of an AlertmanagerConfig that limits it to alerts from the namespace of the AlertmanagerConfig itself. In the `kube-triage` namespace, the route of the agent would then only receive alerts about pods in `kube-triage`. Put the AlertmanagerConfig in the namespace of the Alertmanager instead, with `alertmanagerConfig.namespace`, as the [example values](#example-values-file) do. With Prometheus Operator 0.95 and no strategy set, an AlertmanagerConfig in the namespace of the Alertmanager gets no such matcher, while AlertmanagerConfig objects in other namespaces, such as those of other teams, stay limited to their own namespace. The node alerts carry no namespace label at all, so only a route without such a matcher receives them.

[Verify](#verify) shows the generated route after the installation. Only if it has a matcher for a namespace, set the strategy of the Alertmanager to `OnNamespaceExceptForAlertmanagerNamespace`, which removes the matcher for the namespace of the Alertmanager only. Check that your operator offers it:

```sh
kubectl explain alertmanager.spec.alertmanagerConfigMatcherStrategy.type
```

The output lists `OnNamespaceExceptForAlertmanagerNamespace` under `ENUM`. Set the strategy in the values of the kube-prometheus-stack. If you keep those values in a file, add this and upgrade the release as you usually do:

```yaml
alertmanager:
  alertmanagerSpec:
    alertmanagerConfigMatcherStrategy:
      type: OnNamespaceExceptForAlertmanagerNamespace
```

Otherwise, upgrade the release with its current values and chart version. The commands assume the release `kube-prometheus-stack` in the `monitoring` namespace, which `helm list --all-namespaces` confirms:

```sh
KPS_VERSION=$(helm get metadata kube-prometheus-stack --namespace monitoring | sed -n 's/^VERSION: //p')
helm upgrade kube-prometheus-stack oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --namespace monitoring \
  --version "$KPS_VERSION" \
  --reuse-values \
  --set alertmanager.alertmanagerSpec.alertmanagerConfigMatcherStrategy.type=OnNamespaceExceptForAlertmanagerNamespace \
  --wait
```

Helm prints `Release "kube-prometheus-stack" has been upgraded.` If the operator does not list the strategy, `None` removes the namespace matcher from every AlertmanagerConfig in the cluster. On a cluster shared by several teams, use the plain route of [Other Prometheus setups](#other-prometheus-setups) in the Alertmanager configuration instead.

The Prometheus URL of the agent is `http://prometheus-operated.monitoring.svc:9090`, because the operator creates the `prometheus-operated` Service for every Prometheus that it runs. Use the namespace of your Prometheus in place of `monitoring`.

### Other Prometheus setups

Without the Prometheus Operator, set `serviceMonitor.enabled`, `prometheusRule.enabled`, and `alertmanagerConfig.enabled` to `false`, and configure Prometheus and Alertmanager yourself.

kube-state-metrics must be scraped with `honor_labels: true`. Otherwise Prometheus renames the `namespace` and `pod` labels of each metric to `exported_namespace` and `exported_pod`, and the alerts name the kube-state-metrics pod instead of the failing pod.

Write the triage rules to a rule file and add it to `rule_files` in the configuration of Prometheus:

```sh
helm template kube-triage-agent deploy/helm/kube-triage-agent \
  --set serviceMonitor.enabled=false --set prometheusRule.enabled=true \
  --api-versions monitoring.coreos.com/v1/PrometheusRule \
  --show-only templates/prometheusrule.yaml | sed -n '/^spec:/,$p' | sed -e '1d' -e 's/^  //' > kube-triage-rules.yaml
```

The file starts with `groups:` and holds the ten rules. Add `--set` options for the durations and the namespace matcher of [Production tuning](#production-tuning) to change them. Then add a route and a receiver to the configuration of Alertmanager. Put the route first under `routes`, with `continue: true`, so that the alerts also reach your other receivers:

```yaml
route:
  routes:
    - receiver: kube-triage-agent
      matchers:
        - triage = "enabled"
      group_by: [alertname, namespace, pod]
      group_wait: 10s
      group_interval: 1m
      repeat_interval: 4h
      continue: true
receivers:
  - name: kube-triage-agent
    webhook_configs:
      - url: http://kube-triage-agent.kube-triage.svc:8080/webhook/alertmanager
        send_resolved: true
```

Merge both parts into your existing `route` and `receivers` rather than replacing them. When Alertmanager runs outside the cluster, it cannot reach this URL, so expose the Service of the agent through an ingress with TLS and set a [webhook token](deployment.md#webhook-token).

## Image options

### The published image

Each release publishes the image to `ghcr.io/danlix2000/kube-triage-agent` and the chart to `oci://ghcr.io/danlix2000/charts/kube-triage-agent`, as [Cutting a release](development.md#cutting-a-release) describes. The chart uses the image of its own version by default, so `image.repository` and `image.tag` need no change. Check which versions exist:

```sh
helm show chart oci://ghcr.io/danlix2000/charts/kube-triage-agent
```

It prints the chart with its `version` and `appVersion`. If the command fails, your machine cannot reach the registry. If your cluster cannot reach it either, build the image yourself.

### Your own registry

Build the image for the architecture of your nodes, which `kubectl get nodes --label-columns kubernetes.io/arch` shows as `amd64` or `arm64`, and push it to a registry that the cluster can pull from:

```sh
IMAGE=YOUR_REGISTRY/kube-triage-agent:0.2.0
AGENT_IMAGE="$IMAGE" AGENT_PLATFORM=linux/amd64 make image
docker push "$IMAGE"
```

Replace `YOUR_REGISTRY` with the host and path of your registry, such as `registry.example.com/platform`, and log in to it with `docker login` first. Use `linux/arm64` for arm64 nodes. Then set `image.repository` to the part of `$IMAGE` before the colon and `image.tag` to `0.2.0`.

For Amazon ECR, create the repository and log in, then use the repository URL as the registry. Nodes of an EKS cluster in the same account can pull from it without a pull secret:

```sh
REGION=YOUR_CLUSTER_REGION
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws ecr create-repository --region "$REGION" --repository-name kube-triage-agent \
  --image-scanning-configuration scanOnPush=true
aws ecr get-login-password --region "$REGION" \
  | docker login --username AWS --password-stdin "${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"
IMAGE="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com/kube-triage-agent:0.2.0"
```

`YOUR_CLUSTER_REGION` is the region of your cluster, such as `us-east-1`. Then build and push with the two commands above. For another private registry, create a pull secret in the `kube-triage` namespace and list it in `imagePullSecrets`:

```sh
kubectl create namespace kube-triage
kubectl --namespace kube-triage create secret docker-registry registry-credentials \
  --docker-server=YOUR_REGISTRY_HOST --docker-username=YOUR_USER --docker-password=YOUR_TOKEN
```

### A local test cluster

A kind cluster cannot pull from your Docker daemon. Build the image and load it into the nodes instead, where `kind get clusters` lists the name of your cluster:

```sh
IMAGE=kube-triage-agent:0.2.0
AGENT_IMAGE="$IMAGE" make image
kind load docker-image "$IMAGE" --name YOUR_KIND_CLUSTER
```

Then set `image.repository` to `kube-triage-agent` and `image.tag` to `0.2.0`. The default pull policy `IfNotPresent` uses the loaded image.

## LLM options

Choose one model. Each option ends with the `llm` values to put into your values file.

### Amazon Bedrock on an existing EKS cluster

The agent receives temporary AWS credentials through EKS Pod Identity, so no keys are stored in the cluster. First enable the model for your account and make the first call, as [Enable model access](llm-providers.md#enable-model-access) shows. Then create the IAM policy `kube-triage-bedrock-invoke` with the commands of [IAM policy to invoke the model](llm-providers.md#iam-policy-to-invoke-the-model), using the region of your cluster in place of `us-east-1`.

Set the cluster, its region, and your account. `aws eks list-clusters --region YOUR_CLUSTER_REGION` lists the clusters of a region:

```sh
CLUSTER_NAME=YOUR_CLUSTER_NAME
REGION=YOUR_CLUSTER_REGION
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
```

Check that the EKS Pod Identity Agent add-on runs:

```sh
aws eks describe-addon --region "$REGION" --cluster-name "$CLUSTER_NAME" \
  --addon-name eks-pod-identity-agent --query addon.status --output text
```

It prints `ACTIVE`. If it fails with `ResourceNotFoundException`, install the add-on and wait until it is active:

```sh
aws eks create-addon --region "$REGION" --cluster-name "$CLUSTER_NAME" --addon-name eks-pod-identity-agent
aws eks wait addon-active --region "$REGION" --cluster-name "$CLUSTER_NAME" --addon-name eks-pod-identity-agent
```

Create the IAM role. Its trust policy lets only the `kube-triage-agent` service account in the `kube-triage` namespace of this cluster assume it:

```sh
cat > kube-triage-trust-policy.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"Service": "pods.eks.amazonaws.com"},
      "Action": ["sts:AssumeRole", "sts:TagSession"],
      "Condition": {
        "StringEquals": {
          "aws:RequestTag/eks-cluster-name": "${CLUSTER_NAME}",
          "aws:RequestTag/kubernetes-namespace": "kube-triage",
          "aws:RequestTag/kubernetes-service-account": "kube-triage-agent"
        }
      }
    }
  ]
}
EOF
aws iam create-role --role-name kube-triage-agent \
  --assume-role-policy-document file://kube-triage-trust-policy.json
aws iam attach-role-policy --role-name kube-triage-agent \
  --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/kube-triage-bedrock-invoke"
```

`create-role` prints the role with its `Arn`, and `attach-role-policy` prints nothing. Associate the role with the service account of the agent:

```sh
aws eks create-pod-identity-association --region "$REGION" --cluster-name "$CLUSTER_NAME" \
  --namespace kube-triage --service-account kube-triage-agent \
  --role-arn "arn:aws:iam::${ACCOUNT_ID}:role/kube-triage-agent"
```

It prints the association with its `associationId`. The service account does not have to exist yet. Pods that already ran before the association need a restart to receive credentials. Use these values, with the region of your cluster and an inference profile whose prefix matches it, as [Regions and inference profiles](llm-providers.md#regions-and-inference-profiles) explains:

```yaml
llm:
  provider: bedrock
  region: us-east-1
  model: us.anthropic.claude-haiku-4-5-20251001-v1:0
```

### The Anthropic API

Create a key in the [Claude Console](https://console.anthropic.com/settings/keys) and store it in a Secret. The first command waits for input without showing it. Paste the key and press Enter:

```sh
read -rs ANTHROPIC_API_KEY
kubectl create namespace kube-triage
printf '%s' "$ANTHROPIC_API_KEY" | kubectl --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=ANTHROPIC_API_KEY=/dev/stdin
```

To store the Slack webhook URL in the same Secret, load it as [notifications.md](notifications.md#create-a-slack-app-and-an-incoming-webhook) shows and create the Secret with both keys instead. The process substitutions work in bash and zsh and keep the values out of the process list:

```sh
kubectl --namespace kube-triage create secret generic kube-triage-agent \
  --from-file=ANTHROPIC_API_KEY=<(printf '%s' "$ANTHROPIC_API_KEY") \
  --from-file=SLACK_WEBHOOK_URL=<(printf '%s' "$SLACK_WEBHOOK_URL")
```

Use these values. An empty model uses `claude-opus-5-5`, and [llm-providers.md](llm-providers.md#anthropic-api) lists the provider settings:

```yaml
existingSecret: kube-triage-agent
llm:
  provider: anthropic
  region: ""
  model: ""
```

### An existing Ollama endpoint

The endpoint must be reachable from the pods, and the model must be downloaded on it. Check both from a temporary pod, with the URL of your endpoint, such as `http://ollama.ollama.svc:11434` for an Ollama Service in the cluster:

```sh
kubectl run ollama-check --rm --attach --restart=Never --image=curlimages/curl:8.23.0 -- \
  curl --silent --max-time 5 YOUR_OLLAMA_URL/api/tags
```

It prints the downloaded models as JSON, then `pod "ollama-check" deleted`. kubectl also prints `If you don't see a command prompt, try pressing enter.`, which you can ignore. On a kind cluster on Linux, `make ollama-bridge` makes the Ollama of your machine reachable at the gateway of the `kind` network, as [Path A](path-a-kind-ollama.md#how-the-agent-reaches-ollama) explains. Use a model that calls tools:

```yaml
llm:
  provider: ollama
  region: ""
  model: qwen3:4b-instruct
  baseUrl: YOUR_OLLAMA_URL
```

With Ollama, the agent allows 900 seconds for each request and for the investigation loop by default. In the [recorded evaluation](evaluation.md#results), no run of `qwen3:4b-instruct` on a CPU-only laptop with 8 cores reached this limit. On a machine with a GPU, you can use the larger default model `qwen3:8b`.

## Slack

Create the Slack app and the webhook, store the URL in a Secret, and set `existingSecret` and `config.notifiers` in your values file, as [Path D in notifications.md](notifications.md#path-d-the-agent-in-an-existing-cluster) shows. [notifications.md](notifications.md#what-the-slack-message-contains) also describes the message and how deduplication limits repeated messages.

## Example values file

[examples/values-existing-cluster.yaml](../examples/values-existing-cluster.yaml) is a complete values file for a cluster with the kube-prometheus-stack in the `monitoring` namespace and Bedrock as the model. Copy it and adjust it:

```sh
cp examples/values-existing-cluster.yaml my-values.yaml
```

| Value | Change it when |
| --- | --- |
| `image.repository`, `image.tag` | You run your own build, as [Image options](#image-options) shows |
| `existingSecret` | You created a Secret for Slack or the Anthropic API |
| `config.prometheusUrl` | Prometheus runs in another namespace or without the operator |
| `llm` | You use another model, as [LLM options](#llm-options) shows |
| `release` labels | Your kube-prometheus-stack release has another name, or its selectors need other labels |
| `alertmanagerConfig.namespace` | Alertmanager runs in another namespace |
| `prometheusRule`, `alertmanagerConfig` | You configure Prometheus and Alertmanager without the operator. Set `enabled: false` for both. |

## Install, verify, and uninstall

### Install

```sh
helm upgrade --install kube-triage-agent deploy/helm/kube-triage-agent \
  --namespace kube-triage \
  --create-namespace \
  --values my-values.yaml \
  --wait
```

To install a published release instead of the clone, replace `deploy/helm/kube-triage-agent` with `oci://ghcr.io/danlix2000/charts/kube-triage-agent` and add `--version` with the version of the release. Helm prints `STATUS: deployed` and the notes of the chart, which name the PrometheusRule and the AlertmanagerConfig when they are enabled. The release name `kube-triage-agent` and the namespace `kube-triage` must stay as they are when you use Bedrock, because the Pod Identity association names that service account.

If Helm fails with `no PrometheusRule resource type` or `no AlertmanagerConfig resource type`, the cluster has no Prometheus Operator. Disable those templates as [Other Prometheus setups](#other-prometheus-setups) describes.

### Verify

Check that the agent runs:

```sh
kubectl --namespace kube-triage get pods
kubectl --namespace kube-triage logs deployment/kube-triage-agent | grep -E 'Starting the webhook server|Investigation workers started'
```

The pod shows `READY` `1/1` and `STATUS` `Running`. The first log line names the model in its `llm` field, and the second lists the notifiers.

Check that the agent can read pods but cannot read Secrets or delete anything:

```sh
kubectl auth can-i list pods --all-namespaces --as system:serviceaccount:kube-triage:kube-triage-agent
kubectl auth can-i get secrets --all-namespaces --as system:serviceaccount:kube-triage:kube-triage-agent
kubectl auth can-i delete pods --all-namespaces --as system:serviceaccount:kube-triage:kube-triage-agent
```

They print `yes`, `no`, and `no`.

With the Prometheus Operator, check that Prometheus loaded the rules and scrapes the agent, and that Alertmanager loaded the route. The operator and the configuration reloaders apply new resources within about a minute, so wait a minute after the installation. Forward both in a second terminal and leave them running:

```sh
kubectl --namespace monitoring port-forward service/prometheus-operated 9090:9090 &
kubectl --namespace monitoring port-forward service/alertmanager-operated 9093:9093
```

Back in the first terminal:

```sh
curl --silent 'http://localhost:9090/api/v1/rules?type=alert' | grep -o '"name":"kube-triage-agent"'
curl --silent 'http://localhost:9090/api/v1/targets?state=active' | grep -o '"scrapePool":"serviceMonitor/kube-triage/kube-triage-agent/0"' | head -n 1
curl --silent http://localhost:9093/api/v2/status | grep -o 'monitoring/kube-triage-agent/kube-triage-agent' | head -n 1
```

Each command prints one line: the rule group, the scrape pool of the ServiceMonitor, and the receiver that the operator generated from the AlertmanagerConfig, named after its namespace, its name, and the receiver. An empty result a minute after the installation means that a selector does not match, as [Compatibility](#compatibility) explains. The rules also appear at <http://localhost:9090/alerts> in the `kube-triage-agent` group, and the generated route at <http://localhost:9093/#/status>, with the receiver `monitoring/kube-triage-agent/kube-triage-agent` and only the matcher `triage="enabled"`. A second matcher for a namespace limits the route, as [AlertmanagerConfig matcher strategy](#kube-prometheus-stack) explains.

### Uninstall

> [!WARNING]
> These commands act on the current context of kubectl and do not ask for confirmation. Check it with `kubectl config current-context` first. Deleting the `kube-triage` namespace removes everything in it, including its Secrets and objects that this guide did not create.

```sh
helm uninstall kube-triage-agent --namespace kube-triage --wait
kubectl delete namespace kube-triage
```

Helm prints `release "kube-triage-agent" uninstalled` and removes the PrometheusRule and the AlertmanagerConfig as well. For Bedrock, also remove the association, the role, and the policy, unless another workload uses them. `CLUSTER_NAME`, `REGION`, and `ACCOUNT_ID` must be set in this terminal, as [Amazon Bedrock on an existing EKS cluster](#amazon-bedrock-on-an-existing-eks-cluster) shows:

```sh
ASSOCIATION_ID=$(aws eks list-pod-identity-associations --region "$REGION" --cluster-name "$CLUSTER_NAME" \
  --namespace kube-triage --service-account kube-triage-agent --query 'associations[0].associationId' --output text)
aws eks delete-pod-identity-association --region "$REGION" --cluster-name "$CLUSTER_NAME" \
  --association-id "$ASSOCIATION_ID"
aws iam detach-role-policy --role-name kube-triage-agent \
  --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/kube-triage-bedrock-invoke"
aws iam delete-role --role-name kube-triage-agent
aws iam delete-policy --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/kube-triage-bedrock-invoke"
```

## Send a test alert

### Through Alertmanager

This test posts an alert straight to Alertmanager, which routes it to the agent like any other alert. It checks the route, the agent, the model, and the notifiers without waiting for a rule.

Create a small test pod for the alert to name. It runs as a non-root user with a read-only root filesystem, so it also starts in namespaces that enforce the restricted Pod Security level, and it writes a single log line, so the investigation stays short:

```sh
kubectl create namespace kube-triage-test
kubectl --namespace kube-triage-test apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: triage-test
  labels:
    app.kubernetes.io/name: triage-test
spec:
  restartPolicy: Never
  securityContext:
    runAsNonRoot: true
    runAsUser: 65534
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: triage-test
      image: busybox:1.38.0
      command: ["sh", "-c", "echo 'triage test pod started' && sleep 3600"]
      resources:
        requests:
          cpu: 5m
          memory: 8Mi
        limits:
          memory: 16Mi
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
EOF
kubectl --namespace kube-triage-test wait pod/triage-test --for=condition=Ready --timeout=2m
```

kubectl prints `namespace/kube-triage-test created`, `pod/triage-test created`, and `pod/triage-test condition met`. The pod lives in its own namespace, so the test also confirms that the route receives alerts from namespaces other than that of the AlertmanagerConfig. If you limited `alertmanagerConfig.matchers` to some namespaces, create the pod in one of them instead.

With the port-forward to Alertmanager of [Verify](#verify) running, post an alert about the test pod:

```sh
curl --silent --show-error --header 'Content-Type: application/json' \
  --data '[{"labels": {"alertname": "KubeTriageTestAlert", "namespace": "kube-triage-test", "pod": "triage-test", "severity": "info", "triage": "enabled"}, "annotations": {"summary": "Test alert for kube-triage-agent"}}]' \
  http://localhost:9093/api/v2/alerts
```

`curl` prints nothing when Alertmanager accepts the alert. Follow the agent:

```sh
kubectl --namespace kube-triage logs --follow deployment/kube-triage-agent
```

About 10 seconds later, the log shows `Alert queued for investigation` with `"alert_name": "KubeTriageTestAlert"` and `"target": "kube-triage-test/triage-test"`, and when the investigation finishes, the report and `Notification sent` for each notifier. The test pod is healthy, so the report usually finds no root cause. A report followed by `Notification sent` confirms the flow, whether the model or the evidence fallback wrote it.

After the report has arrived, delete the test pod with its namespace:

```sh
kubectl delete namespace kube-triage-test
```

kubectl prints `namespace "kube-triage-test" deleted`. The test alert resolves on its own after 5 minutes, and the agent skips resolved alerts.

### Through a failing workload

This test also checks the alert rules. With a local model on a CPU, start it after the report of the first test has arrived, because such a model serves one investigation at a time. Create a workload that exits on start:

```sh
kubectl create namespace kube-triage-test
kubectl --namespace kube-triage-test create deployment crash-test --image=busybox:1.38.0 -- \
  sh -c 'echo "fatal: required environment variable DATABASE_URL is not set" && exit 1'
```

kubectl prints `namespace/kube-triage-test created` and `deployment.apps/crash-test created`. After `prometheusRule.for.crashLooping`, 5 minutes by default, plus up to a minute for the evaluation, `ContainerCrashLooping` fires, and the agent investigates it. The report names the missing `DATABASE_URL` variable. Then delete the workload with its namespace:

```sh
kubectl delete namespace kube-triage-test
```

## Production tuning

**Alert durations.** `prometheusRule.for` sets how long each condition must hold. Shorter durations report sooner but also fire during rollouts, node drains, and slow image pulls. The defaults are 5 minutes for crash loops, 2 minutes for out-of-memory kills, 10 minutes for image pull failures, 15 minutes for pods that are not ready, 15 minutes for pending claims, 5 minutes for failed Jobs, 15 minutes for autoscalers at their maximum, 5 minutes for Services without ready endpoints, 10 minutes for nodes that are not ready, and 10 minutes for node pressure. The kube-prometheus-stack uses 15 minutes for `KubePodCrashLooping`, `KubePodNotReady`, `KubeJobFailed`, `KubeHpaMaxedOut`, and `KubeNodeNotReady`, 10 minutes for `KubeNodePressure`, and an hour for `KubeContainerWaiting`.

**Repeats and cooldown.** `alertmanagerConfig.repeatInterval` sets how often Alertmanager sends an alert that keeps firing again, and `config.dedupCooldownMinutes` how long the agent ignores an alert that it has already queued. A persistent incident produces one report when it starts and one more per repeat interval, as long as the repeat interval is longer than the cooldown. The example values send a report at most every 4 hours. [notifications.md](notifications.md#repeated-alerts-deduplication-and-cooldown) shows every case.

**Concurrency.** `config.maxConcurrentInvestigations` sets how many investigations run at the same time, 2 by default, and 100 more alerts can wait in the queue. With a hosted model, raise it as far as the request and token quotas of your account allow. A local model on a CPU serves one request at a time, so keep the default.

**Resources.** The agent requests 100m CPU and 256 MiB of memory, with limits of 1 CPU and 512 MiB, sized for 2 investigations at a time. As a starting point, raise the memory limit by about 128 MiB for every additional concurrent investigation, and watch `container_memory_working_set_bytes` of the pod.

**Namespaces.** `prometheusRule.namespaceMatcher` limits the triage rules with a PromQL label matcher. The default `namespace!~"kube-system"` watches every namespace except `kube-system`, and `namespace=~"payments|orders"` watches only those two. This setting decides which alerts start an investigation. It does not limit what the service account of the agent can read. To limit the route as well, which also covers alerts from other rules, add a matcher to `alertmanagerConfig.matchers`, which must all match:

```yaml
alertmanagerConfig:
  matchers:
    - name: triage
      value: enabled
      matchType: "="
    - name: namespace
      value: payments|orders
      matchType: "=~"
```

**Standard alerts instead of the triage rules.** To investigate the alerts of the kube-prometheus-stack instead of the triage rules, set `prometheusRule.enabled` to `false` and route them by name. Do not route both, because the same failure would then be investigated twice under two alert names:

```yaml
prometheusRule:
  enabled: false
alertmanagerConfig:
  matchers:
    - name: alertname
      value: KubePodCrashLooping|KubePodNotReady|KubeContainerWaiting|KubeJobFailed|KubeHpaMaxedOut|KubeNodeNotReady|KubeNodePressure
      matchType: "=~"
```

The standard alerts about Jobs, autoscalers, and nodes carry the pod label of kube-state-metrics, and the agent investigates the Job, autoscaler, or node that they name instead, as [architecture.md](architecture.md#gather_evidence) describes. Some standard alerts have no triage rule, such as `KubePersistentVolumeFillingUp` and `KubeDeploymentReplicasMismatch`. Add them to the pattern to have them investigated as well. `KubeDeploymentReplicasMismatch` also fires for every Deployment whose pods fail, so it adds a second report about the Deployment next to the report about its pod.

**Webhook token.** To accept alerts only from Alertmanager, store a token for the agent and for the AlertmanagerConfig and set `alertmanagerConfig.bearerTokenSecret.name`, as [Path D in deployment.md](deployment.md#path-d-an-existing-cluster) shows.

**Network access.** `networkPolicy.enabled: true` admits traffic to the agent only from the `monitoring` namespace, when the network plugin of the cluster enforces NetworkPolicies. With `networkPolicy.egress.enabled: true`, also allow the Kubernetes API, Prometheus, the model endpoint, and Slack in `networkPolicy.egress.rules`, as [NetworkPolicy](deployment.md#networkpolicy) describes.

## Common errors

| Symptom | Fix |
| --- | --- |
| `helm upgrade --install` fails with `clusterroles.rbac.authorization.k8s.io is forbidden` | Install with an identity that has cluster-admin rights. [Details](troubleshooting.md#helm-cannot-create-the-clusterrole) |
| The agent pod shows `ImagePullBackOff` | No release with that version is published, or the cluster cannot reach your registry. [Details](troubleshooting.md#the-agent-pod-cannot-pull-its-image) |
| The rule group `kube-triage-agent` does not appear in Prometheus | The rule selector needs the `release` label. [Details](troubleshooting.md#prometheus-does-not-load-the-rules-or-scrape-the-agent) |
| Alerts fire in Prometheus, but the agent never logs `Alert queued for investigation` | The Alertmanager does not select the AlertmanagerConfig, or its matcher strategy limits the route. [Details](troubleshooting.md#alertmanager-does-not-route-alerts-to-the-agent) |
| The report shows `NoCredentialsError` or `AccessDeniedException` from Bedrock | Check the Pod Identity association and restart the agent. [Details](troubleshooting.md#the-agent-on-an-existing-eks-cluster-has-no-aws-credentials) |
