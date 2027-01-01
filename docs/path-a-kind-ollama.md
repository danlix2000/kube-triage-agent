# Path A: kind with Ollama

This guide runs the whole system on your machine: a local Kubernetes cluster with kind, Prometheus and Alertmanager, and the agent, which uses a local model through Ollama. It needs no cloud account and no API key.

## What you get

- A kind cluster named `kube-triage` with one control plane node and one worker node.
- The kube-prometheus-stack in the `monitoring` namespace: Prometheus, Alertmanager, Grafana, and the demo alert rules.
- The agent in the `kube-triage` namespace, installed with its Helm chart and a read-only service account. Alertmanager sends it every alert labelled `triage: enabled`.
- Investigations by `qwen3:4b-instruct` on a CPU-only machine, or `qwen3:8b` with a GPU, running in Ollama on your machine.
- The full automatic flow: a demo scenario breaks a workload, Prometheus detects it, Alertmanager sends the alert, and the agent writes its report to its log. [notifications.md](notifications.md#path-a-the-agent-in-the-kind-cluster) adds Slack.

**Shared guides:** [prerequisites.md](prerequisites.md) for the tools, [llm-providers.md](llm-providers.md#path-a-ollama-in-the-kind-cluster) for the model, [notifications.md](notifications.md#path-a-the-agent-in-the-kind-cluster) for Slack, [configuration.md](configuration.md#path-a) for the settings, [deployment.md](deployment.md#path-a-the-kind-cluster) for the Helm chart and the webhook token, and [troubleshooting.md](troubleshooting.md#by-path) for problems.

## Prerequisites

| Tool | Install |
| --- | --- |
| Git and GNU Make | [prerequisites.md](prerequisites.md#git-and-gnu-make) |
| Docker | [prerequisites.md](prerequisites.md#docker) |
| kind 0.33.0 or later | [prerequisites.md](prerequisites.md#kind) |
| kubectl | [prerequisites.md](prerequisites.md#kubectl) |
| Helm 3.8 or later | [prerequisites.md](prerequisites.md#helm) |
| uv | [prerequisites.md](prerequisites.md#uv) |
| Ollama | [prerequisites.md](prerequisites.md#ollama) |
| socat, on Linux only | [prerequisites.md](prerequisites.md#socat) |

The machine needs about 10 GB of free memory and 15 GB of free disk space: about 3.5 GB of memory for the cluster and 6 GB for the default model. With 8 GB of memory in total, use the smaller model, as [Choose and download the model](#choose-and-download-the-model) shows.

## Investigation duration

The time for one investigation depends mostly on where the model runs. These durations were measured:

| Where the model runs | Duration of one investigation |
| --- | --- |
| `qwen3:4b-instruct` on a CPU-only laptop with 8 cores | 757.5 seconds at the median and 996.5 seconds at the 90th percentile, in the [recorded evaluation](evaluation.md#summary-per-model) |
| `qwen3:4b-instruct` on a laptop with a 4-core Intel Core i5 and no GPU | About 10 minutes in a single run, maintainer-confirmed |
| Claude Haiku 4.5 on Amazon Bedrock, as in [Path B](path-b-kind-bedrock.md) | 8.3 seconds at the median, in the same evaluation |

No duration has been recorded for a GPU or Apple silicon, where Ollama does not depend on the CPU. The agent gives a local model up to 900 seconds for each request and for the investigation loop, so that a slow CPU can still produce a report written by the model.

## Commands

Run every command from the root of the repository. Each command prints what it does, and the text after it describes the output to expect.

> **On Linux, keep `make ollama-bridge` running.** With Docker Engine on Linux, the agent in the cluster reaches Ollama only through the bridge, which [Start the Ollama bridge on Linux](#start-the-ollama-bridge-on-linux) starts in a second terminal after `make up`. Without it, every report falls back to the raw evidence, and its summary says that the agent could not connect to Ollama and that you should run `make ollama-bridge`. macOS with Docker Desktop needs no bridge.

### Clone the repository

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
```

Git prints `Cloning into 'kube-triage-agent'...` and the progress of the download.

### Check the prerequisites

```sh
make prereqs
```

You should see:

```text
Checking prerequisites:
  docker   found
  kind     found
  kubectl  found
  helm     found
  uv       found
All prerequisites are installed.
```

A missing tool prints `missing` with an installation link, and a stopped Docker daemon prints a message to start Docker. `make prereqs` does not check Ollama and socat. [Ollama](prerequisites.md#ollama) shows how to check Ollama.

### Choose and download the model

| Your machine | Model |
| --- | --- |
| A GPU supported by Ollama, or a Mac with Apple silicon, and 16 GB of memory | `qwen3:8b`, the default |
| A CPU without a GPU, or 8 GB of memory | `qwen3:4b-instruct` |

For the default model, run:

```sh
ollama pull qwen3:8b
```

Ollama downloads about 5.2 GB and ends with `success`.

For the smaller model, download it and export `LLM_MODEL` in the same terminal that runs `make up`, so that the agent uses it:

```sh
ollama pull qwen3:4b-instruct
export LLM_MODEL=qwen3:4b-instruct
```

Ollama downloads about 2.5 GB and ends with `success`. The export prints nothing.

`make up` and `make deploy` pass `LLM_MODEL` to the agent, and also `LLM_TIMEOUT_SECONDS` and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` when you export them. Without them, the agent uses 900 seconds for each model request and for the investigation loop with Ollama, which suits a CPU without a GPU.

### Create the cluster, the monitoring stack, and the agent

```sh
make up
```

`make up` runs these targets in order. You can also run them one by one:

| Target | What it does | Output when it succeeds |
| --- | --- | --- |
| `make cluster` | Creates the kind cluster from [deploy/kind/cluster.yaml](../deploy/kind/cluster.yaml) and adds the `kind-kube-triage` context to your kubeconfig | Both nodes with `STATUS` `Ready` |
| `make monitoring` | Installs the kube-prometheus-stack chart with [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml) and applies the demo alert rules | `Applying the demo alert rules.` and the pods of the `monitoring` namespace, all `Running` |
| `make image` | Builds the agent image `kube-triage-agent:dev` | `naming to docker.io/library/kube-triage-agent:dev` |
| `make load` | Copies the image into the kind nodes | `Image: "kube-triage-agent:dev" ... loading...` |
| `make deploy` | Installs the Helm chart with [deploy/kind/agent-values.yaml](../deploy/kind/agent-values.yaml) and the Ollama URL for your platform | `The agent reaches Ollama at http://...:11434.` and the agent pod with `READY` `1/1` |

The run ends with the agent pod:

```text
NAME                                 READY   STATUS    RESTARTS   AGE
kube-triage-agent-6c9f8d7b5d-x2k8q   1/1     Running   0          20s
```

The name suffix differs on every installation. Every command in this guide passes the `kind-kube-triage` context explicitly, so none of them acts on another cluster in your kubeconfig.

On Linux with Docker Engine, `make deploy` also prints `Warning: Ollama does not answer on http://172.18.0.1:11434`, because Ollama listens only on `127.0.0.1`. The next command fixes that. On macOS with Docker Desktop, the pods reach Ollama through `host.docker.internal` and no warning appears.

### Start the Ollama bridge on Linux

Skip this on macOS with Docker Desktop. On Linux, this step is required: the agent reaches Ollama only while the bridge runs. Open a second terminal in the repository and run:

```sh
make ollama-bridge
```

You should see:

```text
Forwarding 172.18.0.1:11434 to 127.0.0.1:11434.
The agent reaches Ollama at http://172.18.0.1:11434. Press Ctrl+C to stop the bridge.
```

The address is the gateway of the `kind` Docker network on your machine and can differ. Leave the bridge running while you use the agent. It forwards only the address that the cluster uses to Ollama, so Ollama stays unreachable from other machines on your network. [design-decisions.md](design-decisions.md#a-socat-bridge-instead-of-exposing-ollama-on-the-network) explains the choice.

### Trigger a demo incident

Back in the first terminal:

```sh
make scenario NAME=crashloop
```

You should see:

```text
namespace/demo created
deployment.apps/payments-api created
Applied the crashloop scenario. Expect the ContainerCrashLooping alert in Alertmanager.
```

The scenario deploys an app that exits on start, because a required environment variable is missing. It only simulates an incident for this demo. With real workloads, the alert rules fire on real failures in the same way, and nothing has to be triggered by hand.

### Watch the agent

```sh
make logs
```

The command follows the log of the agent until you press Ctrl+C. It prints JSON log lines and the plain text reports. The requests of the health probes and the metrics scrapes are not logged, so the log shows only startup, alerts, and investigations.

About two minutes after the scenario started, Alertmanager sends the alert and the agent logs:

```text
{"time": "...", "level": "info", "logger": "kube_triage_agent.server", "message": "Alert queued for investigation", "investigation_id": "ae7c68b686da42738c6cb04627437abb", "alert_name": "ContainerCrashLooping", "target": "demo/payments-api-7fd767d755-6cp9d", "fingerprint": "0b73cf540c95df90"}
{"time": "...", "level": "info", "logger": "kube_triage_agent.server", "message": "Investigation started", ...}
{"time": "...", "level": "info", "logger": "kube_triage_agent.agent.graph", "message": "Gathered 6 evidence records", ...}
```

When the investigation finishes, the agent logs `Investigation completed` with `"generated_by": "llm"`, followed by the report. This report came from `qwen3:4b-instruct` on a laptop CPU without a GPU, 8 minutes after the alert arrived:

```text
Triage report: ContainerCrashLooping on demo/payments-api-7fd767d755-lkssd (container payments-api)
Severity: critical   Fingerprint: 8b7fe401beefab97

Summary
  The payments-api container is failing to start because the required environment variable
  DATABASE_URL is not set, causing a fatal error during initialization.

Probable root cause
  The environment variable DATABASE_URL is missing in the container configuration of the
  payments-api container in the pod payments-api-7fd767d755-lkssd.

Category: missing_config   Confidence: high

Key evidence
  - [pod_logs] payments-api starting fatal: required environment variable DATABASE_URL is not set
  - [pod_status] containers with unready status: [payments-api], reason: ContainersNotReady
  - [owner_workload] Deployment does not have minimum availability. AvailableReplicas: 0

Remediation steps
  1. Add the DATABASE_URL environment variable to the payments-api container in the deployment
     configuration with a valid database connection string.

Suggested commands (not executed by the agent)
  $ kubectl edit deployment payments-api -n demo
    Modify the deployment to include the DATABASE_URL environment variable in the container
    configuration

Generated by llm using ollama/qwen3:4b-instruct with prompt v1 in 494.2s: 1 iterations, 0 tool calls, stop reason model_finished, 1 report attempts.
```

This report was captured with prompt v1, and the current prompt is v2. The wording differs between runs and models. [validation.md](validation.md#recorded-reports) contains a report of a hosted model for the same scenario.

A database connection string usually contains a password. In a real application, supply it through a Kubernetes Secret that the Deployment references with `secretKeyRef`, not as a plaintext environment value or a command-line argument.

## Verify

The setup works when the report shows `Category: missing_config` and ends with `Generated by llm`. These checks show each part on its own.

Open the user interfaces. Each command forwards a local port and runs until you press Ctrl+C, so run each one in its own terminal:

| Command | URL | What to look for |
| --- | --- | --- |
| `make prometheus` | <http://localhost:9090/alerts> | The `ContainerCrashLooping` rule in the `kube-triage-demo` group is `Firing` |
| `make alertmanager` | <http://localhost:9093> | The `ContainerCrashLooping` alert with the label `triage="enabled"` |
| `make grafana` | <http://localhost:3000> | Dashboards of the cluster. The command prints the user name and password. |

If a local port is already in use, forward another one, for example `kubectl --context kind-kube-triage --namespace monitoring port-forward service/kube-prometheus-stack-grafana 3001:80`.

Prove that the agent can only read:

```sh
make rbac-check
```

The command impersonates the service account of the agent with `kubectl auth can-i` and ends with `All checks passed. The agent can read its evidence, cannot read Secrets, and cannot change any resource.` It fails if the agent could change any resource or read Secrets.

Run the other scenarios. `make scenarios` lists them with their expected alerts, and [scenarios/README.md](../scenarios/README.md) describes them:

```sh
make scenarios
make scenario NAME=oomkilled
```

The agent investigates an alert with the same fingerprint only once within 30 minutes, as [notifications.md](notifications.md#repeated-alerts-deduplication-and-cooldown) explains. `hpa-maxed` needs metrics-server, so run `make metrics-server` once before you apply it.

To measure how well the model diagnoses every scenario, including the chaos scenarios, run `make eval` as [evaluation.md](evaluation.md#ollama) shows. Run `make undeploy` first, so that the agent in the cluster does not investigate the scenarios of the evaluation as well.

### Investigate from your machine

The agent also runs from your machine against the same cluster, which is useful to test a model or a prompt without rebuilding the image. Install the Python environment once:

```sh
make install
```

Find the pod of the scenario and print the evidence that the tools return for it, with the same redaction and evidence size limits as in an investigation:

```sh
POD=$(kubectl --context kind-kube-triage --namespace demo get pods \
  --selector app.kubernetes.io/name=payments-api --output jsonpath='{.items[0].metadata.name}')
uv run kube-triage inspect --context kind-kube-triage --namespace demo --pod "$POD"
```

Run the full investigation and print the report. `--alert-name` selects the evidence that the agent gathers first, as the matching alert would. On a machine without a GPU, keep `LLM_MODEL=qwen3:4b-instruct` exported:

```sh
uv run kube-triage investigate --context kind-kube-triage --namespace demo --pod "$POD" \
  --alert-name ContainerCrashLooping
```

The report has the same format as in the log. Its severity is `not provided`, because no alert supplied one. Add `--verbose` to log the progress of the agent, or `--json` to print the report as JSON. For a scenario that breaks an object other than a pod, such as `job-failure`, name the object with `--label` instead of `--pod`, as [scenarios/README.md](../scenarios/README.md#investigate-a-scenario-from-your-terminal) shows. To include the Prometheus metrics, run `make prometheus` in another terminal and add `--prometheus-url http://localhost:9090`.

## How the agent reaches Ollama

`make deploy` sets the URL at which the agent pod reaches Ollama on your machine:

- **Docker Desktop**, on macOS, Windows, and Linux: `http://host.docker.internal:11434`. Docker Desktop forwards this name to the host, and Ollama needs no change.
- **Docker Engine on Linux**: the gateway address of the `kind` Docker network, such as `http://172.18.0.1:11434`. Ollama listens only on `127.0.0.1` by default, so `make ollama-bridge` forwards the gateway address to it with socat.

To use another URL, set `OLLAMA_URL` when you run `make deploy`, for example `OLLAMA_URL=http://192.0.2.10:11434 make deploy`, where `192.0.2.10` stands for the address of a machine that runs Ollama.

Instead of the bridge, Ollama can listen on all addresses through an override of its systemd service. Run `sudo systemctl edit ollama`, add the lines below, save, and run `sudo systemctl restart ollama`:

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
```

Ollama then also accepts connections from other machines on your network, so block port 11434 for them with a firewall.

## Teardown

> [!WARNING]
> These commands delete without asking for confirmation. They act only on the kind cluster `kube-triage` of this repository, and `make clean` deletes this cluster with everything in it.

Stop `make logs`, `make ollama-bridge`, and any port-forward with Ctrl+C. Then remove what you no longer need:

| Command | What it removes | Output |
| --- | --- | --- |
| `make scenario-reset` | The `demo` namespace with every scenario | `namespace "demo" deleted` |
| `make undeploy` | The agent and the `kube-triage` namespace | `release "kube-triage-agent" uninstalled` |
| `make clean` | The whole kind cluster, including the monitoring stack | `Deleting cluster "kube-triage" ...` |

`make clean` alone removes everything that this guide created in the cluster. To free the disk space of the model as well, run `ollama rm qwen3:8b`.

## Common errors

| Symptom | Fix |
| --- | --- |
| kubectl fails with `net/http: TLS handshake timeout` after `make cluster` | A VPN or firewall blocks the `kind` Docker network. Allow its subnet or disconnect the VPN. [Details](troubleshooting.md#kubectl-reports-a-tls-handshake-timeout) |
| A kind node fails with `too many open files` | Raise the inotify limits of the host. [Details](troubleshooting.md#kind-nodes-fail-with-too-many-open-files) |
| The report says `Generated by fallback`, and its summary says that the agent could not connect to Ollama | The pod cannot reach Ollama. On Linux, start `make ollama-bridge` and keep it running. [Details](troubleshooting.md#the-agent-cannot-reach-ollama) |
| `make ollama-bridge` says that socat is not installed | Install [socat](prerequisites.md#socat). |
| No `Alert queued for investigation` line appears | Check the alert in Alertmanager and wait about two minutes after the scenario starts. [Details](troubleshooting.md#no-report-appears) |
| The last line of the report contains `stop reason time_limit` and the report says `Generated by fallback` | The model is too slow even for the limits of 900 seconds. Use `qwen3:4b-instruct`, or raise the limits. [Details](troubleshooting.md#the-investigation-stops-at-the-time-limit) |
| The agent pod shows `ErrImageNeverPull` | Run `make image load deploy`. [Details](troubleshooting.md#the-agent-pod-does-not-start) |
