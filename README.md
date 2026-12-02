# kube-triage-agent

[![CI](https://github.com/danlix2000/kube-triage-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/danlix2000/kube-triage-agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/danlix2000/kube-triage-agent)](https://github.com/danlix2000/kube-triage-agent/releases)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)

kube-triage-agent is an AI agent that investigates Kubernetes alerts on its own. When Prometheus Alertmanager sends it an alert, it gathers the evidence an on-call engineer would look at first (pod status, events, logs, the owning workload, its rollout history, Jobs, autoscalers, volume claims, Service endpoints, node conditions and events, and metrics), lets a language model investigate further with strictly read-only tools, and delivers a root cause analysis with remediation steps to Slack or the console. It never changes the cluster and never reads Secrets. It runs with a free local model through Ollama, or with Claude on Amazon Bedrock, from a laptop kind cluster to Amazon EKS. To try it, follow the [Quick start](#quick-start), which runs everything on your machine for free.

## Highlights

- **Read-only by construction.** The ClusterRole allows only `get`, `list`, and `watch` and never includes Secrets, a static test rejects any write call in the code, and `make rbac-check` proves the permissions on a live cluster.
- **Evidence first, model second.** The agent gathers the core evidence for each alert type in code before the model sees anything, so even a small local model starts from the facts that usually decide the root cause.
- **Safe to point at a model.** Every tool output is redacted before it reaches the model, the investigation is bounded in turns and time, a request that runs too long is cancelled, and a report built from the evidence replaces a model that fails.
- **Runs where you run Kubernetes.** A free local model through Ollama by default, Claude on Amazon Bedrock with EKS Pod Identity and no access keys, the Anthropic API, or any OpenAI compatible endpoint.
- **Packaged for real clusters.** A Helm chart with a values schema, optional PrometheusRule and AlertmanagerConfig resources, and manifests validated with kubeconform, plus Terraform for EKS checked with tests, tflint, and checkov.
- **Tested like production code.** Unit tests that never call a real model, cluster, or endpoint, mypy in strict mode, a coverage floor of 90 percent in CI, and an end-to-end test that runs the flow from a failing pod to a report on a kind cluster, with a fake model, for every pull request.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img alt="Architecture: Prometheus detects a failing pod, Alertmanager routes the alert to the agent, the agent investigates with read-only tools and an LLM, and sends the report to Slack or the console" src="docs/images/architecture-light.svg">
</picture>

Once the agent is deployed, every investigation runs automatically, with no human action:

1. **Prometheus detects a problem.** Alert rules watch containers, volume claims, Jobs, autoscalers, Services, and nodes, for a crash loop, an out-of-memory kill, an image that cannot be pulled, a pod that never becomes ready, a claim that stays pending, a failed Job, an autoscaler at its maximum, a Service without ready endpoints, or a node that is not ready or under pressure.
2. **Alertmanager sends the alert to the agent.** Alerts labeled `triage: enabled` go to the webhook of the agent, which skips duplicates and queues the rest.
3. **The agent investigates with read-only tools.** It first gathers the core evidence for the alert in code, then lets the model call more read-only tools within a fixed budget of turns and time. All tool output is redacted before the model sees it.
4. **The report is delivered.** The agent writes a structured report with the probable root cause, the key evidence, remediation steps, and suggested commands that it never runs, and sends it to Slack, the console, or both.

The demo scenarios in this repository only simulate incidents, so that you can watch this flow in a demo or a test. With real workloads, the alert rules fire on real failures, and nothing has to be triggered by hand. [docs/architecture.md](docs/architecture.md) describes the components in detail.

## Example report

Claude Haiku 4.5 on Amazon Bedrock wrote this report for the `crashloop` scenario in 8 seconds, without needing any tool call beyond the evidence that the agent gathered first:

```text
Triage report: ContainerCrashLooping on demo/payments-api-7fd767d755-gctqh
Severity: not provided   Fingerprint: 55cee9d2c47d1ecd

Summary
  The payments-api container in pod payments-api-7fd767d755-gctqh is in CrashLoopBackOff because it
  cannot start. The application logs show that the required environment variable DATABASE_URL is not
  set, causing the container to exit with code 1 on every restart attempt.

Probable root cause
  The Deployment/payments-api is missing the required DATABASE_URL environment variable in its pod
  specification. The container starts, logs 'payments-api starting', then immediately fails with
  'fatal: required environment variable DATABASE_URL is not set' and exits.

Category: missing_config   Confidence: high

Key evidence
  - [pod_logs] fatal: required environment variable DATABASE_URL is not set
  - [pod_status] Container state is 'waiting' with reason 'CrashLoopBackOff' and exit_code 1
  - [pod_status] Container spec shows only LOG_LEVEL and PAYMENT_PROVIDER env variables.
    DATABASE_URL is absent
  - [pod_events] 176 BackOff events since pod creation, indicating repeated restart failures
  - [previous_logs] Previous instance shows identical failure: 'fatal: required environment variable
    DATABASE_URL is not set'

Remediation steps
  1. Add the DATABASE_URL environment variable to the Deployment/payments-api pod specification with
     the correct database connection string.
  2. Apply the updated Deployment manifest to trigger a rollout and start new pod replicas with the
     required configuration.

Suggested commands (not executed by the agent)
  $ kubectl set env deployment/payments-api DATABASE_URL=<database-connection-string> -n demo
    Add the missing DATABASE_URL environment variable to the Deployment
  $ kubectl get pod payments-api-7fd767d755-gctqh -n demo -o yaml
    Verify the current environment variables in the pod specification
  $ kubectl logs payments-api-7fd767d755-gctqh -n demo
    Confirm the container starts successfully after the fix is applied

Generated by llm using bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0 with prompt v1 in 8.1s: 1 iterations, 0 tool calls, stop reason model_finished, 1 report attempts.
```

This report was captured with prompt v1, and the current prompt is v2. This run was started with `kube-triage investigate`, so no alert supplied a severity. Reports from Alertmanager show the severity of the alert, such as `critical`. In Slack, the same report becomes a message with a colored bar for the severity, as [docs/notifications.md](docs/notifications.md#what-the-slack-message-contains) shows.

## Accuracy

`kube-triage eval` scored two models on all 14 [demo and chaos scenarios](#demo-scenarios), without Prometheus metrics:

| Model | Runs | Category | Root cause | Median time per investigation |
| --- | --- | --- | --- | --- |
| Claude Haiku 4.5 on Amazon Bedrock, `us.anthropic.claude-haiku-4-5-20251001-v1:0` | 42, 3 per scenario | 86% (36/42) | 100% (42/42) | 8.3 s |
| `qwen3:4b-instruct` on Ollama, on a CPU-only laptop with 8 cores | 14, 1 per scenario | 57% (8/14) | 71% (10/14) | 757.5 s |

Root cause counts the reports that name the key facts of the scenario, such as the missing variable. Haiku named them in every run, but chose the wrong category in 6 runs: `oom` instead of `unknown` in all 3 runs of `container-kill`, `missing_config` instead of `storage` in 2 runs of `pvc-pending`, and `probe_misconfiguration` instead of `dependency_failure` in 1 run of `backend-partition`. The local model chose the wrong category in 6 of 14 scenarios and missed the root cause in 4: `hpa-maxed`, `no-endpoints`, `container-kill`, and `memory-stress`. [docs/evaluation.md](docs/evaluation.md#results) describes the methodology, every wrong result with its reason, and the known limitations.

## Choose your path

| Path | Cluster | Model | Cost | How investigations start | Guide |
| --- | --- | --- | --- | --- | --- |
| **A: local and free** | kind on your machine | Ollama with `qwen3:4b-instruct` on a CPU-only machine, or `qwen3:8b` with a GPU | Free | Automatically, from Alertmanager | [docs/path-a-kind-ollama.md](docs/path-a-kind-ollama.md) |
| **B: local cluster with Bedrock** | kind on your machine | Claude Haiku 4.5 on Amazon Bedrock, called from your machine | About USD 0.01 to 0.02 per investigation | From your terminal, with `kube-triage investigate` or a test alert | [docs/path-b-kind-bedrock.md](docs/path-b-kind-bedrock.md) |
| **C: Amazon EKS with Bedrock** | EKS with two Spot nodes, created by Terraform | Claude Haiku 4.5 on Amazon Bedrock, through EKS Pod Identity | About USD 0.20 per hour, plus USD 0.01 to 0.02 per investigation | Automatically, from Alertmanager | [docs/path-c-eks-bedrock.md](docs/path-c-eks-bedrock.md) |
| **D: your existing cluster** | Any cluster with Prometheus, kube-state-metrics, and Alertmanager, such as one with the kube-prometheus-stack | Bedrock through EKS Pod Identity, the Anthropic API, or your Ollama endpoint | The cost of the model only | Automatically, from Alertmanager, for the triage rules of the chart or the standard alerts of the kube-prometheus-stack | [docs/existing-cluster.md](docs/existing-cluster.md) |

Start with Path A if you are new to the project, and use Path D to run the agent on a cluster that you already operate. Each guide lists its prerequisites, its cost, every command with the output to expect, how to verify the result, the teardown, and the common errors.

## Quick start

This runs Path A from a fresh clone. It needs Docker, kind, kubectl, Helm, uv, GNU Make, and Ollama, which [docs/prerequisites.md](docs/prerequisites.md) shows how to install, plus socat on Linux, and about 10 GB of free memory.

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
make prereqs
```

On a machine with a GPU or Apple silicon, download the default model and create everything:

```sh
ollama pull qwen3:8b
make up
```

On a laptop without a GPU, use the smaller model instead. `make up` passes `LLM_MODEL` to the agent:

```sh
ollama pull qwen3:4b-instruct
export LLM_MODEL=qwen3:4b-instruct
make up
```

`make up` creates the kind cluster, installs Prometheus, Alertmanager, and Grafana with the demo alert rules, builds the agent image, and deploys the agent. It takes about 5 to 10 minutes and ends with the agent pod `Running`. On Linux, it also prints a warning that Ollama does not answer. Fix that with the Ollama bridge, in a second terminal that you leave open. macOS with Docker Desktop does not need it:

```sh
make ollama-bridge
```

Back in the first terminal, simulate an incident and follow the agent:

```sh
make scenario NAME=crashloop
make logs
```

About two minutes later, the agent logs `Alert queued for investigation`, and when the investigation finishes, it prints the report. On a laptop CPU without a GPU, the local investigation takes several minutes, and the agent gives a local model up to 900 seconds per request. With a GPU, it takes seconds. `make clean` deletes the cluster again. [Path A](docs/path-a-kind-ollama.md) explains each command, what you should see, and what to do when something goes wrong.

## Get reports in Slack

The agent posts each report to a Slack channel through an incoming webhook when `NOTIFIERS` includes `slack`. [docs/notifications.md](docs/notifications.md) shows how to create the Slack app and the webhook, store the URL in a Kubernetes Secret, enable the notifier on kind and on EKS, and how deduplication limits repeated messages.

## Configuration

The agent reads every setting from environment variables, and from a `.env` file in the current directory, where the environment takes precedence. [.env.example](.env.example) lists every variable with its default. In Kubernetes, the Helm chart sets these variables from its values and from an existing Secret, as [docs/deployment.md](docs/deployment.md#helm-chart) describes.

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_KUBE_CONFIG_MODE` | `auto` | How to load Kubernetes credentials: `auto`, `in_cluster`, or `kubeconfig`. `auto` uses the service account of the pod when `KUBERNETES_SERVICE_HOST` is set, and kubeconfig otherwise. |
| `KUBE_TRIAGE_KUBE_CONTEXT` | current context | Kubeconfig context to use. The kubeconfig file is found through `KUBECONFIG` or `~/.kube/config`. |
| `KUBE_TRIAGE_K8S_TIMEOUT_SECONDS` | `10` | Timeout of each Kubernetes API request. A failed connection is retried once. |
| `KUBE_TRIAGE_PROMETHEUS_URL` | empty | Base URL of the Prometheus HTTP API, such as `http://localhost:9090`. Empty skips the Prometheus metrics. |
| `KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS` | `10` | Timeout of each Prometheus query |
| `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS` | `8000` | Maximum size in characters of each tool output, after redaction. The minimum is 500. |
| `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` | `5` | Maximum number of model turns in the investigation loop, from 1 to 20 |
| `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` | `900` for ollama, `300` otherwise | Time budget of the investigation loop. The report is written after the loop ends. |
| `KUBE_TRIAGE_SERVER_HOST` | `127.0.0.1` | Address of the webhook server. The container uses `0.0.0.0`. |
| `KUBE_TRIAGE_SERVER_PORT` | `8080` | Port of the webhook server |
| `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES` | `30` | Minutes during which an alert with the same fingerprint is not investigated again. `0` turns deduplication off. |
| `KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS` | `2` | Maximum number of investigations at the same time, from 1 to 32 |
| `WEBHOOK_TOKEN` | empty | When set, the webhook requires `Authorization: Bearer <token>`. Keep it in a Secret. |
| `NOTIFIERS` | `console` | Comma separated list of notifiers: `console` and `slack` |
| `SLACK_WEBHOOK_URL` | empty | URL of the Slack incoming webhook, required by the `slack` notifier. Keep it in a Secret. |
| `LLM_PROVIDER` | `ollama` | `ollama`, `bedrock`, `anthropic`, `openai`, or `fake` |
| `LLM_MODEL` | provider default | `qwen3:8b` for ollama, `us.anthropic.claude-haiku-4-5-20251001-v1:0` for bedrock, and `claude-opus-5-5` for anthropic. Required for openai. |
| `LLM_BASE_URL` | provider default | Base URL of the model API. Ollama defaults to `http://localhost:11434`. Set it for any OpenAI compatible endpoint. |
| `LLM_REGION` | AWS configuration | AWS region for bedrock. It must match the prefix of the inference profile, such as `us-east-1` for `us.`. |
| `LLM_TEMPERATURE` | model default | Sampling temperature from 0 to 2. Leave it empty for anthropic and bedrock, because current Claude models reject it. |
| `LLM_THINKING` | `false` | Thinking mode of Ollama models. Off keeps CPU-only machines fast. |
| `LLM_TIMEOUT_SECONDS` | `900` for ollama, `300` otherwise | Timeout of each model request. A request that reaches it is cancelled, which also stops the generation in Ollama. |
| `LLM_MAX_TOKENS` | provider default | Maximum output tokens per request: 4096 for ollama and openai, 16000 for anthropic and bedrock |
| `LLM_CONTEXT_WINDOW` | `8192` | Context window in tokens that Ollama allocates. The investigation is kept small enough to fit. |
| `LLM_API_KEY` | empty | API key for anthropic and openai. Empty uses `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. |

The agent also honors the standard variables of its libraries: `KUBECONFIG` for the kubeconfig file, `AWS_PROFILE` and the other AWS variables for the bedrock provider, and `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`. Invalid values stop the agent with an error that names the variable. [docs/llm-providers.md](docs/llm-providers.md) explains the providers and models.

The make targets read these variables:

| Variable | Used by | Default | Description |
| --- | --- | --- | --- |
| `NAME` | `make scenario` | none | Name of the scenario to apply, such as `crashloop` |
| `POD` | `make send-test-alert` | the pod of the sample alert | Name of the pod that the test alert names |
| `LLM_PROVIDER`, `LLM_MODEL` | `make deploy`, `make up` | `ollama`, provider default | Provider and model of the agent in the kind cluster |
| `LLM_TIMEOUT_SECONDS`, `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` | `make deploy`, `make up` | provider default | Time limits of the agent in the kind cluster |
| `OLLAMA_URL` | `make deploy`, `make up` | detected | URL at which the agent pod reaches Ollama |
| `AGENT_IMAGE` | `make image`, `make load`, `make deploy` | `kube-triage-agent:dev` | Name and tag of the agent image |
| `AGENT_PLATFORM` | `make image` | the local platform | Platform of the image, such as `linux/amd64` |
| `MONITORING_VALUES` | `make monitoring`, `make up` | none | Extra values file for the kube-prometheus-stack |
| `ARGS` | `make eval` | none | Options of `kube-triage eval`, such as `--model fake --scenario crashloop`, as [docs/evaluation.md](docs/evaluation.md#run-the-evaluation) lists |

Run `make` to list every target with a short description.

### Change a setting on each path

The variables reach the agent in a different way on each path. Each Helm value under `config` and `llm` in [values.yaml](deploy/helm/kube-triage-agent/values.yaml) corresponds to one variable, such as `config.dedupCooldownMinutes` for `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES`, which the examples change.

**Path A.** `make deploy` passes `LLM_PROVIDER`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` to the agent, for example `LLM_MODEL=qwen3:8b make deploy`. Set any other value with Helm, and run the command again after `make deploy`, which resets it:

```sh
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent --kube-context kind-kube-triage \
  --namespace kube-triage --reuse-values --set config.dedupCooldownMinutes=60 --wait
```

**Path B.** Add the variable to `.env` in the root of the repository, or export it, before `make run` or `kube-triage investigate`:

```sh
echo 'KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES=60' >> .env
```

**Path C.** Use the `helm upgrade` command of Path A with `--kube-context kube-triage-aws`, and run it again after `make aws-up`, which resets it. Change the model and the region in `terraform.tfvars` instead, because the IAM policy of the agent must name the same model, as [Path C: switch models](docs/llm-providers.md#path-c-switch-models) shows.

**Path D.** Set the value in `my-values.yaml` and run the install command of [Path D](docs/existing-cluster.md#install) again.

## Demo scenarios

Each scenario in [scenarios](scenarios) breaks a workload in the `demo` namespace in a common way and triggers one of the demo alert rules. They only simulate incidents, for demos and for evaluating the agent. `make eval` applies each scenario in a namespace of its own, investigates it with one or more models, and reports the accuracy, duration, tokens, and cost of each model, as [docs/evaluation.md](docs/evaluation.md) describes.

| Scenario | What breaks | Expected alert | Root cause category |
| --- | --- | --- | --- |
| [crashloop](scenarios/crashloop/README.md) | The app exits on start because a required environment variable is missing | `ContainerCrashLooping` | `missing_config` |
| [oomkilled](scenarios/oomkilled/README.md) | The container allocates more memory than its limit allows | `ContainerOOMKilled` | `oom` |
| [imagepull](scenarios/imagepull/README.md) | The image tag does not exist | `ContainerImagePullFailing` | `image_not_found` |
| [bad-config](scenarios/bad-config/README.md) | The app fails on start because a ConfigMap holds an invalid value | `ContainerCrashLooping` | `invalid_config` |
| [readiness-failure](scenarios/readiness-failure/README.md) | The readiness probe targets the wrong port, so the pod never becomes ready | `PodNotReady` | `probe_misconfiguration` |
| [pvc-pending](scenarios/pvc-pending/README.md) | A PersistentVolumeClaim requests a StorageClass that does not exist, so its pod is never scheduled | `PersistentVolumeClaimPending` | `storage` |
| [job-failure](scenarios/job-failure/README.md) | A Job rejects its input on every attempt until it reaches its backoff limit | `JobFailed` | `job_failure` |
| [no-endpoints](scenarios/no-endpoints/README.md) | A Service selector matches no pod, so a client that calls the Service never becomes ready | `ServiceWithoutReadyEndpoints` | `dependency_failure` |
| [permission-denied](scenarios/permission-denied/README.md) | The ServiceAccount of an app may not list ConfigMaps, so the app exits with a Forbidden error | `ContainerCrashLooping` | `permission_denied` |
| [dependency-failure](scenarios/dependency-failure/README.md) | An app cannot resolve the service it depends on, so it never becomes ready | `PodNotReady` | `dependency_failure` |
| [hpa-maxed](scenarios/hpa-maxed/README.md) | An autoscaler runs at its maximum replicas and still cannot reach its CPU target | `HorizontalPodAutoscalerMaxedOut` | `scaling_limit` |

`hpa-maxed` needs metrics-server, which `make metrics-server` installs into the kind cluster. Node pressure has no scenario, because exhausting the memory, disk, or process IDs of a node would strain the machine that runs kind. [scenarios/README.md](scenarios/README.md) lists the acceptable categories and the key facts that a correct report names for each scenario.

The chaos scenarios break a healthy frontend and backend while they run, with [Chaos Mesh](https://chaos-mesh.org) experiments, which is closer to real incidents. `make chaos-install` installs Chaos Mesh into the kind cluster, restricted to the namespaces of the scenarios, and `make eval` runs them like the others:

| Scenario | What breaks | Expected alert | Root cause category |
| --- | --- | --- | --- |
| [backend-partition](scenarios/chaos/backend-partition/README.md) | A network partition cuts the frontend off from the backend, so the frontend fails its readiness probe | `PodNotReady` | `dependency_failure` |
| [memory-stress](scenarios/chaos/memory-stress/README.md) | A memory stress pushes the backend container past its memory limit | `ContainerOOMKilled` | `oom` |
| [container-kill](scenarios/chaos/container-kill/README.md) | The backend container is killed every 30 seconds, which its evidence cannot attribute to a cause | `ContainerCrashLooping` | `unknown` |

[docs/evaluation.md](docs/evaluation.md#chaos-scenarios) describes the Chaos Mesh setup and its safety limits.

How to run them depends on the path:

- **Paths A and B.** `make scenarios` lists them, `make scenario NAME=<name>` applies one, and `make scenario-reset` deletes the `demo` namespace with every scenario in it. In Path A, the alert reaches the agent about two minutes after the scenario starts. In Path B, investigate the pod, or the Job, claim, autoscaler, or Service of the scenario, from your terminal, as [Path B](docs/path-b-kind-bedrock.md#investigate-the-pod) shows.
- **Path C.** Apply the manifests with kubectl, as [Path C](docs/path-c-eks-bedrock.md#trigger-a-demo-incident) shows. The alert reaches the agent about two minutes later.
- **Path D.** The `make scenario` targets work only on the kind cluster. Apply a manifest with `kubectl create namespace demo` and `kubectl apply -f scenarios/crashloop/manifest.yaml`. The triage rules of the chart then fire after their durations of 2 to 15 minutes. [Send a test alert](docs/existing-cluster.md#send-a-test-alert) shows a smaller test workload.

## Security model

- **Read-only Kubernetes access.** The ClusterRole allows only `get`, `list`, and `watch` on pods, pod logs, events, nodes, workloads, Jobs, CronJobs, autoscalers, PersistentVolumeClaims, StorageClasses, Services, and EndpointSlices, as [deployment.md](docs/deployment.md#rbac) lists. It excludes Secrets, exec, port-forward, and every write. ConfigMaps are excluded unless `rbac.readConfigMaps` is set. `make rbac-check` proves this on a live cluster.
- **Read-only code.** The agent uses the Kubernetes Python client with explicit read calls, never kubectl or a shell. A test fails on any call that would create, change, delete, connect to, or read Secrets. Only the evaluation harness, `kube-triage eval`, changes a cluster: it applies its scenarios and chaos experiments with kubectl and your own credentials in namespaces that it labels, and deletes them afterwards.
- **No automatic actions.** Suggested commands are text for a human, marked as not executed. Every tool is bound to the namespace of the alert.
- **Untrusted input stays data.** Log lines and events can be written by anyone who runs a workload. The system prompt tells the model to treat them as data, and the model can only call the read-only tools.
- **Redaction before the model.** Tokens, keys, passwords, and Slack webhook URLs are removed from every tool output, the report, and the log. Environment variable values are never collected.
- **No long-lived credentials.** Sensitive settings come only from a Kubernetes Secret. On EKS, the agent gets temporary AWS credentials from EKS Pod Identity, scoped to one model. Locally, Bedrock uses your own short-lived SSO credentials.
- **Hardened pod.** Non-root user, read-only root filesystem, no capabilities, no privilege escalation, and the `RuntimeDefault` seccomp profile. An optional webhook token and NetworkPolicy restrict who can reach the agent.

[docs/design-decisions.md](docs/design-decisions.md) explains these choices. Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes.

## Tested with

| Setup | Model | How investigations start | Versions |
| --- | --- | --- | --- |
| kind with Ollama | `qwen3:8b` and `qwen3:4b-instruct` | Automatically, from Alertmanager to the agent in the cluster | kind 0.33.0, Kubernetes 1.37, Ollama 0.40, Docker Engine 29 on Linux |
| kind with Bedrock through the CLI | Claude Haiku 4.5 through `us.anthropic.claude-haiku-4-5-20251001-v1:0` | `kube-triage investigate` on your machine | kind 0.33.0, Kubernetes 1.37, AWS CLI 2.34 |
| Amazon EKS with Bedrock | Claude Haiku 4.5 through EKS Pod Identity | Automatically, from Alertmanager to the agent in the cluster | EKS 1.37, Terraform 1.14, AWS provider 6 |
| An existing cluster with the kube-prometheus-stack, installed with Path D | `qwen3:4b-instruct` on an existing Ollama endpoint | Automatically, from the PrometheusRule and the AlertmanagerConfig of the chart | kind 0.33.0, Kubernetes 1.37, kube-prometheus-stack 94.2.1, Prometheus Operator 0.95 |

On a laptop CPU without a GPU, use `qwen3:4b-instruct`, as the [Quick start](#quick-start) shows. The agent then allows 900 seconds per model request by default. The end-to-end workflow in CI creates a kind cluster on every pull request, deploys the agent with the `fake` provider, applies the crashloop scenario, and waits for the completed investigation. A second job runs the evaluation harness with the `fake` provider on two scenarios.

## Documentation

| Page | Content |
| --- | --- |
| [docs/prerequisites.md](docs/prerequisites.md) | Install commands for every tool on Linux and macOS |
| [docs/path-a-kind-ollama.md](docs/path-a-kind-ollama.md), [docs/path-b-kind-bedrock.md](docs/path-b-kind-bedrock.md), [docs/path-c-eks-bedrock.md](docs/path-c-eks-bedrock.md), [docs/existing-cluster.md](docs/existing-cluster.md) | The four guides |
| [docs/notifications.md](docs/notifications.md) | Slack setup, the message format, and deduplication |
| [docs/llm-providers.md](docs/llm-providers.md) | Providers, models, cost, and the complete Amazon Bedrock setup |
| [docs/architecture.md](docs/architecture.md) | Components, the sequence of an investigation, data flow, and failure handling |
| [docs/evaluation.md](docs/evaluation.md) | How `kube-triage eval` measures and compares models on the scenarios, the Chaos Mesh setup of the chaos scenarios, how to read the results, and the measured results with their known limitations |
| [docs/design-decisions.md](docs/design-decisions.md) | Why the agent is built the way it is |
| [docs/deployment.md](docs/deployment.md) | The container image, the Helm chart, and the AWS infrastructure |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Known problems and their fixes |
| [docs/development.md](docs/development.md) | The development setup, the checks, CI, and cutting a release |

## Development

```text
src/kube_triage_agent/   the agent, the webhook server, the tools, the evaluation harness, and the CLI
tests/                   unit tests, which never call a real model, cluster, or endpoint
scenarios/               the demo scenarios and the chaos scenarios with their expected results
deploy/chaos-mesh/       the Chaos Mesh values for the chaos scenarios
deploy/helm/             the Helm chart
deploy/kind/             the kind cluster and the agent values for it
deploy/monitoring/       the kube-prometheus-stack values and the demo alert rules
deploy/aws/terraform/    the EKS deployment
examples/                example values for installing into an existing cluster
scripts/                 the logic behind the make targets
```

The project uses Python 3.12 with uv, ruff, mypy in strict mode, and pytest. `make install` sets up the environment, and `make lint`, `make test`, and `make check-style` run the checks that CI runs. [docs/development.md](docs/development.md) describes the development setup, every check, the CI workflows, and how to cut a release.

## Roadmap

- **GitOps pull request remediation.** Turn the remediation steps into a pull request against the Git repository that defines the workload, so that a human reviews and merges the fix while the agent keeps its read-only access to the cluster.
- **MCP server integration.** Expose the read-only tools as a Model Context Protocol server, so that other agents and assistants can use them, and let the agent use evidence from other MCP servers.
- **Runbook retrieval.** Retrieve the runbooks and past incident notes that match an alert, and give them to the model as additional evidence.

## License

kube-triage-agent is released under the [Apache License 2.0](LICENSE).
