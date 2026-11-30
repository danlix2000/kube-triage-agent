# Getting started

This guide creates a local Kubernetes cluster with kind, installs the Prometheus monitoring stack with the demo alert rules, and opens the Prometheus, Alertmanager, and Grafana user interfaces.

## Prerequisites

| Tool | Purpose | Installation |
| --- | --- | --- |
| Docker | Runs the kind nodes as containers | [Get Docker](https://docs.docker.com/get-started/get-docker/) |
| kind v0.33.0 or later | Creates the local cluster | [kind quick start](https://kind.sigs.k8s.io/docs/user/quick-start/#installation) |
| kubectl | Talks to the cluster | [Install kubectl](https://kubernetes.io/docs/tasks/tools/) |
| Helm 3.8 or later | Installs the monitoring stack from an OCI registry | [Install Helm](https://helm.sh/docs/intro/install/) |
| uv | Manages the Python environment | [Install uv](https://docs.astral.sh/uv/getting-started/installation/) |
| Ollama | Runs the local model of the triage agent | [Download Ollama](https://ollama.com/download) |
| GNU Make | Runs the commands in this guide | Included with the Xcode Command Line Tools on macOS and available from the package manager on Linux |

Give Docker at least 2 CPUs and 6 GB of memory. The cluster with the monitoring stack uses about 3.5 GB. On macOS, set these limits in the Docker Desktop resource settings.

Check that every tool is installed and that the Docker daemon is running:

```sh
make prereqs
```

The command prints an installation link for every missing tool.

## Create the cluster

```sh
make cluster
```

This creates a kind cluster named `kube-triage` with one control plane node and one worker node, as defined in `deploy/kind/cluster.yaml`. kind adds the `kind-kube-triage` context to your kubeconfig and makes it the current context. If the cluster already exists, the command leaves it unchanged and only waits for the nodes to be ready.

All commands in this guide pass the `kind-kube-triage` context explicitly, so they never act on another cluster.

## Install the monitoring stack

```sh
make monitoring
```

This installs the [kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack) Helm chart into the `monitoring` namespace with the values in `deploy/monitoring/values.yaml`, applies the demo alert rules from `deploy/monitoring/alert-rules.yaml`, and waits until Prometheus and Alertmanager are available. Run it again after changing either file to apply the changes.

The values keep resource requests small and disable the components that the demo does not need:

- Scraping of etcd, the controller manager, the scheduler, and kube-proxy, which listen only on localhost inside kind nodes
- Node exporter, because kind nodes are containers and node exporter would report the host machine

Check that every pod in the namespace is ready:

```sh
kubectl --context kind-kube-triage --namespace monitoring get pods
```

## Open the user interfaces

Each command forwards a local port to a service in the cluster and keeps running until you press Ctrl+C. Run each one in its own terminal.

| Command | URL | Notes |
| --- | --- | --- |
| `make prometheus` | <http://localhost:9090> | The Alerts page lists the demo rules in the `kube-triage-demo` group |
| `make alertmanager` | <http://localhost:9093> | Shows active alerts and their receivers |
| `make grafana` | <http://localhost:3000> | Prints the Grafana user name and password before forwarding |

If a local port is already in use, run the port-forward with a different local port, for example:

```sh
kubectl --context kind-kube-triage --namespace monitoring port-forward service/kube-prometheus-stack-grafana 3001:80
```

## Demo alert rules

`deploy/monitoring/alert-rules.yaml` defines a PrometheusRule with alerts that fire after their condition holds for 1 minute:

| Alert | Fires when | Severity |
| --- | --- | --- |
| `ContainerCrashLooping` | A container restarted in the last 10 minutes and is not running, or has been in `CrashLoopBackOff` within the last 5 minutes | `critical` |
| `ContainerOOMKilled` | A container was terminated with `OOMKilled` and restarted within the last 10 minutes | `warning` |
| `ContainerImagePullFailing` | A container is waiting with `ErrImagePull` or `ImagePullBackOff` | `warning` |
| `PodNotReady` | A container in a pending or running pod is not ready for any other reason | `warning` |

Every alert carries the labels `namespace`, `pod`, `container`, `severity`, and `triage: enabled`, and the annotations `summary` and `description`. Pods in the `kube-system` and `monitoring` namespaces are excluded.

## Alert routing

Alertmanager sends every alert labeled `triage: enabled` to the `triage-agent` receiver, a webhook at:

```text
http://kube-triage-agent.kube-triage.svc.cluster.local:8080/webhook/alertmanager
```

Alerts are grouped by `alertname`, `namespace`, and `pod`. A new group is sent after 10 seconds (`group_wait`), changes to a group after 1 minute (`group_interval`), and a group that keeps firing is sent again every hour (`repeat_interval`). Alertmanager also notifies the receiver when an alert resolves.

All other alerts go to the `null` receiver and are not delivered anywhere.

If nothing is listening at the webhook address, Alertmanager logs the failed deliveries and retries them.

## Run failure scenarios

The [scenarios](../scenarios/README.md) directory contains workloads that break in common ways and trigger the demo alerts. List them with their expected alerts:

```sh
make scenarios
```

Apply one scenario to the `demo` namespace:

```sh
make scenario NAME=crashloop
```

The expected alert appears in Alertmanager about 1.5 to 2 minutes later. Open `make alertmanager` to watch it arrive. Several scenarios can run at the same time.

Delete the `demo` namespace and every scenario in it:

```sh
make scenario-reset
```

## Inspect a pod

`kube-triage inspect` prints the evidence that the agent gathers about a pod: its status, events, logs, owner workload, rollout history, namespace events, node conditions, and, when Prometheus is configured, memory and restart metrics. The output is redacted and truncated exactly as it would be for the LLM.

Install the Python environment, start a scenario, and find the name of its pod:

```sh
make install
make scenario NAME=crashloop
kubectl --context kind-kube-triage --namespace demo get pods
```

To include the Prometheus metrics, run `make prometheus` in a separate terminal first. Then inspect the pod, replacing the pod name with the one from the previous command:

```sh
KUBE_TRIAGE_PROMETHEUS_URL=http://localhost:9090 \
  uv run kube-triage inspect --context kind-kube-triage --namespace demo --pod payments-api-7fd767d755-fxhq5
```

Without `KUBE_TRIAGE_PROMETHEUS_URL`, the command skips the metrics. Run `uv run kube-triage inspect --help` for all options, and see [configuration.md](configuration.md) for the environment variables.

## Run the triage agent

`kube-triage investigate` runs the full agent on a pod and prints its triage report. By default it uses a local model through [Ollama](https://ollama.com). Download the default model once:

```sh
ollama pull qwen3:8b
```

On a machine without a GPU or with less than 16 GB of memory, use the smaller model instead:

```sh
ollama pull qwen3:4b-instruct
export LLM_MODEL=qwen3:4b-instruct
```

Run the agent against the pod of a scenario, replacing the pod name with the one from `kubectl get pods` as before. `--alert-name` selects the evidence that the agent gathers first, as it would for the matching alert:

```sh
KUBE_TRIAGE_PROMETHEUS_URL=http://localhost:9090 \
  uv run kube-triage investigate --context kind-kube-triage --namespace demo \
  --pod payments-api-7fd767d755-fxhq5 --alert-name ContainerCrashLooping
```

Add `--json` to print the report as JSON and `--verbose` to log the progress of the agent. On a slow CPU, a local model can take several minutes per request. If the report says that the investigation stopped at the time limit, raise `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` and `LLM_TIMEOUT_SECONDS`. To use a hosted model instead, set `LLM_PROVIDER` as described in [agent.md](agent.md).

## Run the webhook server

`kube-triage serve` receives alerts from Alertmanager and investigates them in the background. Start it in a separate terminal:

```sh
KUBE_TRIAGE_PROMETHEUS_URL=http://localhost:9090 KUBE_TRIAGE_KUBE_CONTEXT=kind-kube-triage make run
```

The server logs JSON lines to stderr and prints each report to stdout. In another terminal, post the sample alert for the pod of the crashloop scenario, replacing the pod name as before:

```sh
make send-test-alert POD=payments-api-7fd767d755-fxhq5
```

The command prints the `202` response with the investigation ID, and the report appears in the terminal of the server when the investigation finishes. [server.md](server.md) describes the endpoints, deduplication, authentication, the Slack notifier, logging, and metrics.

## Run the agent in the cluster

`make up` runs every step of this guide that creates the environment, and then builds the agent image, loads it into the cluster, and installs the agent with Helm:

```sh
make up
```

On Linux, the agent reaches Ollama on the host through a bridge. Start it in a separate terminal and leave it running:

```sh
make ollama-bridge
```

Apply the crashloop scenario and follow the agent. The alert reaches the agent about two minutes later, and the report appears in the logs when the investigation finishes:

```sh
make scenario NAME=crashloop
make logs
```

[deployment.md](deployment.md) describes the image, the Helm chart, its RBAC and secrets, and how the agent reaches Ollama on Docker Desktop and on Linux.

## Delete the cluster

```sh
make clean
```

This deletes the kind cluster and everything running in it.

## Troubleshooting

[troubleshooting.md](troubleshooting.md) covers problems with the agent in the cluster, such as a pod that cannot reach Ollama.

### kubectl reports a TLS handshake timeout

If `make cluster` creates the nodes but kubectl then fails with `net/http: TLS handshake timeout`, something on the host is blocking traffic to the Docker network that kind uses. VPN clients with a firewall or kill switch commonly cause this. Find the subnet of the network:

```sh
docker network inspect kind --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}'
```

Allow the IPv4 subnet in the VPN client, or disconnect the VPN, and run `make cluster` again.
