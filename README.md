<p align="center">
  <img src="docs/images/technologies.png" alt="Kubernetes, Prometheus, LangGraph, LangChain, Python, Ollama, Amazon Bedrock, Amazon EKS, Terraform, Helm, kind, and Slack">
</p>

<h1 align="center">Kube Triage Agent: AI-Powered Kubernetes Incident Investigation</h1>

<p align="center">
  <a href="https://github.com/danlix2000/kube-triage-agent/actions/workflows/ci.yml"><img src="https://github.com/danlix2000/kube-triage-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/danlix2000/kube-triage-agent/actions/workflows/e2e.yml"><img src="https://github.com/danlix2000/kube-triage-agent/actions/workflows/e2e.yml/badge.svg" alt="E2E"></a>
  <a href="https://github.com/danlix2000/kube-triage-agent/releases"><img src="https://img.shields.io/github/v/release/danlix2000/kube-triage-agent?label=Release" alt="Latest release"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.12-3776AB" alt="Python 3.12"></a>
  <a href="docs/existing-cluster.md#prerequisites"><img src="https://img.shields.io/badge/Kubernetes-%3E%3D%201.29-326CE5" alt="Kubernetes 1.29 or later"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/Licence-Apache%202.0-blue" alt="Licence: Apache 2.0"></a>
</p>

**Kube Triage Agent investigates Kubernetes alerts and reports the probable root cause, without changing the cluster.** When Prometheus Alertmanager sends an alert, the agent collects the evidence that an on-call engineer would check first. A language model then looks further with read-only tools, and the agent delivers a structured report to Slack or to its container log. An engineer reviews the report and makes every change.

The model can run locally through Ollama or as a hosted service such as Amazon Bedrock. The agent runs on a local kind cluster, on Amazon EKS, or in an existing Kubernetes cluster.

## Contents

- [Objectives](#objectives)
- [Architecture](#architecture)
- [Technology stack and responsibilities](#technology-stack-and-responsibilities)
- [Agent investigation workflow](#agent-investigation-workflow)
- [Core capabilities](#core-capabilities)
- [Supported incident categories](#supported-incident-categories)
- [Example investigation report](#example-investigation-report)
- [Supported LLM providers](#supported-llm-providers)
- [Deployment options](#deployment-options)
- [Validated test results](#validated-test-results)
- [Security model](#security-model)
- [Getting started](#getting-started)
- [Repository structure](#repository-structure)
- [Supporting documentation](#supporting-documentation)
- [Operational limitations](#operational-limitations)
- [Licence](#licence)

## Objectives

- **Start the diagnosis with the alert.** The agent collects logs, events, and object state as soon as an alert arrives.
- **Keep the investigation read-only.** The service account of the agent cannot change a resource or read a Secret.
- **Depend less on the model.** Code gathers the core evidence first, and a report built from that evidence replaces a model that fails.
- **Bound every investigation.** Fixed limits apply to model turns, tool calls, time, and the size of the conversation.
- **Measure the results.** Fourteen failure scenarios with expected results score each model and expose its mistakes.

## Architecture

![System architecture: Prometheus and Alertmanager detect a failure and call the webhook of the agent, which collects evidence through the Kubernetes API with read-only tools, redacts it, works with one selected model provider, and sends a report to Slack, where an engineer reviews it and applies the fix](docs/images/architecture.png)

Alert rules watch containers, volume claims, Jobs, autoscalers, Services, and nodes. Alertmanager sends every alert with the label `triage: enabled` to the agent, which runs as a single pod with a read-only service account. The [architecture guide](docs/architecture.md) explains the components, the evidence plan, the limits, and the failure handling.

> [!IMPORTANT]
> The agent cannot apply a fix. Suggested commands are text for an engineer and are marked as not executed. A report supports the diagnosis but does not replace it, because a model can be wrong even when it states high confidence. The [validated results](#validated-test-results) include such cases.

## Technology stack and responsibilities

| Responsibility | Technologies |
| --- | --- |
| Failure detection and alert routing | Prometheus, kube-state-metrics, Alertmanager |
| Alert intake and queue | FastAPI, uvicorn, `asyncio` |
| Investigation workflow | LangGraph, LangChain chat models |
| Evidence collection | Kubernetes Python client, Prometheus HTTP API |
| Language models | Ollama, Amazon Bedrock, Anthropic API, OpenAI compatible endpoints |
| Notifications | Slack incoming webhooks, container log |
| Packaging | Docker, Helm, GitHub Container Registry |
| Local cluster | kind |
| AWS infrastructure | Terraform, Amazon EKS, Amazon ECR, Amazon VPC, AWS IAM, AWS KMS, Amazon CloudWatch Logs |
| AWS credentials of the agent | EKS Pod Identity |
| Evaluation and fault injection | `kube-triage eval`, Chaos Mesh |
| Quality checks | pytest, mypy, Ruff, kubeconform, TFLint, Checkov, hadolint, GitHub Actions |

## Agent investigation workflow

![Investigation workflow: alert intake with validation, deduplication, and a queue, then the LangGraph nodes parse_alert, gather_evidence, investigate, and report with redaction, limits, and a fallback report, then delivery to Slack and a change controlled by an engineer](docs/images/investigation-workflow.png)

1. **Intake.** The webhook validates the payload and answers at once. It skips resolved alerts and duplicates, and it queues the others.
2. **Evidence.** The agent identifies the affected object and runs a fixed plan of read-only tools for this kind of alert. No model is involved.
3. **Investigation.** The model reads the redacted evidence and may request more. By default, it has five turns with up to five tool calls each, within 300 seconds for a hosted model or 900 seconds for Ollama.
4. **Report.** The model returns JSON that must match a schema, with one retry. Without a valid reply, the agent builds a fallback report from the evidence, with the category `unknown` and low confidence.
5. **Delivery.** The report is redacted again and sent to the container log, to Slack, or to both. An engineer decides on the next action.

## Core capabilities

| Capability | Behaviour |
| --- | --- |
| Automatic investigation | Starts from Alertmanager. The `kube-triage investigate` command starts the same investigation from a terminal. |
| Evidence for each object | Thirteen Kubernetes tools read pods, logs, events, workloads, rollouts, Jobs, CronJobs, autoscalers, volume claims, Services, and nodes. Two more tools read memory and restart metrics when a Prometheus URL is configured. |
| Bounded model execution | Limits on turns, tool calls, time, and conversation size end every investigation with a recorded stop reason. |
| Fallback report | A model that fails or returns no valid report does not prevent the delivery of the evidence. |
| Redaction | Pattern rules remove known secret formats from the evidence, the alert text, the report, and the log, within their [limits](docs/security.md#redaction-and-its-limits). |
| Deduplication | An alert with the same fingerprint is investigated once within 30 minutes by default. |
| Operational visibility | JSON log lines carry an investigation ID. Prometheus metrics count alerts, investigations, and tokens, and measure durations. |
| Evaluation | `kube-triage eval` scores models on the failure scenarios for category, key facts, duration, and tokens. |

## Supported incident categories

Each report names one of twelve root cause categories. The scenarios reproduce eleven of them in a real cluster.

| Category | Typical cause | Scenario |
| --- | --- | --- |
| `missing_config` | A required variable, ConfigMap, or file does not exist | [crashloop](scenarios/crashloop/README.md) |
| `invalid_config` | A configuration value exists, but the application rejects it | [bad-config](scenarios/bad-config/README.md) |
| `oom` | A container exceeded its own memory limit | [oomkilled](scenarios/oomkilled/README.md), [memory-stress](scenarios/chaos/memory-stress/README.md) |
| `image_not_found` | The image or its tag does not exist in the registry | [imagepull](scenarios/imagepull/README.md) |
| `probe_misconfiguration` | A probe checks a port, path, or command that the application does not serve | [readiness-failure](scenarios/readiness-failure/README.md) |
| `storage` | A volume claim cannot be provisioned or mounted, or a volume is full | [pvc-pending](scenarios/pvc-pending/README.md) |
| `job_failure` | A Job failed, and no more specific category explains why | [job-failure](scenarios/job-failure/README.md) |
| `scaling_limit` | An autoscaler maximum, a quota, or missing node capacity limits the replicas | [hpa-maxed](scenarios/hpa-maxed/README.md) |
| `dependency_failure` | A service that the application needs is unreachable or has no ready endpoints | [no-endpoints](scenarios/no-endpoints/README.md), [dependency-failure](scenarios/dependency-failure/README.md), [backend-partition](scenarios/chaos/backend-partition/README.md) |
| `permission_denied` | RBAC, an admission policy, a registry, or a cloud policy denies a request | [permission-denied](scenarios/permission-denied/README.md) |
| `node_pressure` | A node is not ready or is short of memory, disk space, or process IDs | None, simulated tests only |
| `unknown` | The evidence does not identify a root cause | [container-kill](scenarios/chaos/container-kill/README.md) |

The project includes ten alert rules. The agent also recognises the matching standard alerts of the kube-prometheus-stack, such as `KubePodCrashLooping` and `KubeJobFailed`. The [architecture guide](docs/architecture.md#alert-rules-and-routing) lists the rules and the evidence for each alert.

## Example investigation report

### Recorded console report

Claude Haiku 4.5 wrote this report for the `crashloop` scenario. It was recorded from the command line with prompt v1, in the text form that the console notifier prints. The current prompt is v2. The validation guide contains [the complete report](docs/validation.md#recorded-reports). The marker `[...]` in this excerpt shows where lines are left out:

```text
Triage report: ContainerCrashLooping on demo/payments-api-7fd767d755-gctqh
[...]
Probable root cause
  The Deployment/payments-api is missing the required DATABASE_URL environment variable in its pod
  specification. The container starts, logs 'payments-api starting', then immediately fails with
  'fatal: required environment variable DATABASE_URL is not set' and exits.

Category: missing_config   Confidence: high

Key evidence
  - [pod_logs] fatal: required environment variable DATABASE_URL is not set
  - [pod_status] Container state is 'waiting' with reason 'CrashLoopBackOff' and exit_code 1
[...]
Remediation steps
  1. Add the DATABASE_URL environment variable to the Deployment/payments-api pod specification with
     the correct database connection string.
[...]
Suggested commands (not executed by the agent)
  $ kubectl set env deployment/payments-api DATABASE_URL=<database-connection-string> -n demo
    Add the missing DATABASE_URL environment variable to the Deployment
[...]
Generated by llm using bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0 with prompt v1 in 8.1s: 1 iterations, 0 tool calls, stop reason model_finished, 1 report attempts.
```

The suggested command is quoted as the model wrote it. Supply sensitive database credentials through a Kubernetes Secret, referenced with `secretKeyRef`, not as a plaintext environment value or a command-line argument.

### Slack notification format

The Slack notifier turns each report into one message with a coloured bar for the severity of the alert. The header names the alert and the affected object. The fields show the severity, category, confidence, and container, and the sections below them carry the summary, root cause, key evidence, remediation steps, and suggested commands.

The excerpt above is console output, not a Slack message, and the repository contains no recorded Slack message. The [notification guide](docs/notifications.md#what-the-slack-message-contains) covers the Slack app, the message format, and the delivery limits.

## Supported LLM providers

| Provider | `LLM_PROVIDER` | Default model | Where the evidence is processed | Validation |
| --- | --- | --- | --- | --- |
| Ollama | `ollama`, the default | `qwen3:8b` | On the machine that runs Ollama | Preserved evidence for `qwen3:4b-instruct`, maintainer-confirmed for `qwen3:8b` |
| Amazon Bedrock | `bedrock` | Claude Haiku 4.5 through a US inference profile | In the AWS regions of the inference profile | Preserved evidence for the default model |
| Anthropic API | `anthropic` | `claude-opus-5-5` | By Anthropic | Simulated tests only |
| OpenAI compatible endpoint | `openai` | None, `LLM_MODEL` is required | By the operator of the endpoint | Simulated tests only |

The model must support tool calling. The [provider guide](docs/llm-providers.md) covers models, credentials, access to Amazon Bedrock, and quotas. [Validated test results](#validated-test-results) explains the validation terms.

## Deployment options

| Option and guide | Cluster | Model | Start of an investigation |
| --- | --- | --- | --- |
| [**A: kind with Ollama**](docs/path-a-kind-ollama.md) | On your machine | On your machine | Alertmanager |
| [**B: kind with Amazon Bedrock**](docs/path-b-kind-bedrock.md) | On your machine, with the agent outside the cluster | Hosted by Amazon Bedrock | `kube-triage investigate` or a test alert |
| [**C: Amazon EKS with Amazon Bedrock**](docs/path-c-eks-bedrock.md) | Created by Terraform | Hosted by Amazon Bedrock, with credentials from EKS Pod Identity | Alertmanager |
| [**D: Existing Kubernetes cluster**](docs/existing-cluster.md) | Yours, with Prometheus, kube-state-metrics, and Alertmanager | Amazon Bedrock, the Anthropic API, or your Ollama endpoint | Alertmanager |

Each guide lists the prerequisites, every command with its expected output, the verification, common errors, and the cleanup, and links to the [Slack setup](docs/notifications.md) for its option.

![Amazon EKS and Amazon Bedrock deployment: Terraform creates a VPC with private nodes, an EKS cluster, an ECR repository, and an IAM role, the agent receives temporary credentials through EKS Pod Identity and calls one Bedrock model through a NAT gateway](docs/images/aws-deployment.png)

Option C creates billable AWS resources, and the use of hosted models is billable as well. Read [Teardown](docs/path-c-eks-bedrock.md#teardown) before you run `make aws-down`, because it uninstalls every Helm release in the cluster before it asks for confirmation.

## Validated test results

Each result has one of four bases, which the [validation guide](docs/validation.md) describes in detail:

| Basis | What it covers |
| --- | --- |
| Preserved evidence | The raw records of both model evaluations for v0.2.0, and two complete console reports recorded with prompt v1 |
| Maintainer-confirmed | Setups that the maintainer ran for v0.1.0. The repository holds no log, screenshot, or report of these runs. |
| Simulated tests | Unit tests, and the flow from Alertmanager to a completed investigation on a new kind cluster. CI runs them on every pull request with stubs or a simulated model. |
| Not validated | The Anthropic API, OpenAI compatible endpoints, Amazon EKS with the current release, and [further areas](docs/validation.md#areas-without-validation) |

### Model evaluation

This is preserved evidence. Two models investigated all fourteen scenarios on a kind cluster, recorded for v0.2.0. Neither evaluation had access to Prometheus metrics.

| Model | Investigations | Correct category | Key facts named | Median time | 90th percentile |
| --- | --- | --- | --- | --- | --- |
| Claude Haiku 4.5 on Amazon Bedrock | 42, three per scenario | 86% (36/42) | 100% (42/42) | 8.3 s | 12.7 s |
| `qwen3:4b-instruct` on Ollama, on a CPU-only laptop with 8 cores | 14, one per scenario | 57% (8/14) | 71% (10/14) | 757.5 s | 996.5 s |

- **Key facts named** is a text match and no proof of a correct diagnosis. One Haiku report for `no-endpoints` names every expected fact and still draws the wrong conclusion.
- **Wrong categories of Haiku, 6 of 42.** It reported `oom` instead of `unknown` in all three runs of `container-kill`, `missing_config` instead of `storage` in two runs of `pvc-pending`, and `probe_misconfiguration` instead of `dependency_failure` in one run of `backend-partition`.
- **Wrong categories of the local model, 6 of 14.** They occurred in `bad-config`, `hpa-maxed`, `job-failure`, `backend-partition`, `container-kill`, and `memory-stress`.
- **Confidence does not mark mistakes.** Eleven of these twelve reports stated high confidence.

The [evaluation guide](docs/evaluation.md#results) describes the methodology and explains every wrong result. The raw records are in [docs/evaluation/results](docs/evaluation/results/v0.2.0/).

### Historical setups

The maintainer ran these setups for v0.1.0. No run of them with the current release is preserved or confirmed.

| Setup | Model | Flow | Basis |
| --- | --- | --- | --- |
| kind with Ollama | `qwen3:4b-instruct` | From Alertmanager to the report | Preserved evidence, [report](docs/path-a-kind-ollama.md#watch-the-agent) |
| kind with Ollama | `qwen3:8b` | From Alertmanager to the report | Maintainer-confirmed |
| kind with Amazon Bedrock | Claude Haiku 4.5 | From the command line to the report | Preserved evidence, [report](docs/validation.md#recorded-reports) |
| Amazon EKS with Amazon Bedrock | Claude Haiku 4.5 through EKS Pod Identity | From Alertmanager to the report | Maintainer-confirmed |
| Path D on a kind cluster with the kube-prometheus-stack | `qwen3:4b-instruct` on an existing Ollama endpoint | From the alert rules of the chart to the report | Maintainer-confirmed |

The delivery of reports to a Slack channel is also maintainer-confirmed.

## Security model

![Security boundaries: untrusted alerts and cluster data enter the read-only agent pod, pass pattern-based redaction on the way to the selected model provider, and leave as a report that only a person can act on. A panel lists what the controls do not cover.](docs/images/security-boundaries.png)

- **Read-only access.** The ClusterRole allows `get`, `list`, and `watch` on the evidence resources in every namespace. It grants no access to Secrets and no write, exec, or port-forward permission.
- **Fixed tools.** The model can call only the read-only tools in the code. The image contains no kubectl.
- **Redaction with limits.** Pattern rules remove known secret formats. An unusual format, or a secret that is cut off when a log is shortened, can pass, so treat the model provider and the Slack channel as recipients of log content.
- **Untrusted input.** Logs, events, and alerts can contain text that targets the model. Such text cannot change the cluster, but it can mislead a report.
- **Webhook protection.** A bearer token and a NetworkPolicy restrict access to the agent. Both are disabled by default.
- **Restricted container.** It runs as a non-root user with a read-only root filesystem, without Linux capabilities, and with the `RuntimeDefault` seccomp profile.
- **Temporary AWS credentials.** On EKS, the role of the agent may invoke one Bedrock model and nothing else.

The [security guide](docs/security.md) describes each control with its limits and recommends settings for shared clusters. Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes.

## Getting started

This is Path A, which needs no cloud account. It needs Git, GNU Make, Docker, kind, kubectl, Helm, uv, and Ollama, as well as socat on Linux and about 10 GB of free memory. The [prerequisites](docs/prerequisites.md) show how to install each tool.

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
make prereqs
```

On a machine with a GPU or Apple silicon, download the default model and create the environment:

```sh
ollama pull qwen3:8b
make up
```

On a machine without a GPU, use the smaller model instead:

```sh
ollama pull qwen3:4b-instruct
export LLM_MODEL=qwen3:4b-instruct
make up
```

`make up` creates the kind cluster, installs the monitoring stack with the demo alert rules, builds the image, and deploys the agent. On Linux, the agent reaches Ollama through a bridge. Start it in a second terminal and leave it open. Docker Desktop on macOS does not need it.

```sh
make ollama-bridge
```

Back in the first terminal, start a failure scenario and follow the agent:

```sh
make scenario NAME=crashloop
make logs
```

About two minutes later, the agent logs `Alert queued for investigation`. It prints the report when the investigation ends, which takes several minutes on a CPU. `make clean` deletes the cluster without asking for confirmation. [Path A](docs/path-a-kind-ollama.md) explains each command and its output.

## Repository structure

```text
.
├── .github/workflows/      CI, end-to-end, and release workflows
├── deploy/aws/terraform/   Amazon EKS deployment
├── deploy/chaos-mesh/      Chaos Mesh values for the chaos scenarios
├── deploy/helm/            Helm chart of the agent
├── deploy/kind/            Local cluster and the agent values for it
├── deploy/monitoring/      Values of the kube-prometheus-stack and demo alert rules
├── docs/                   Guides, diagrams, and evaluation results
├── examples/               Example values for an existing cluster
├── scenarios/              Failure scenarios with their expected results
├── scripts/                Logic behind the make targets
├── src/kube_triage_agent/  Agent, webhook server, tools, evaluation, and CLI
├── tests/                  Unit tests without a real model, cluster, or endpoint
├── .env.example            Every environment variable with its default
├── Dockerfile              Build of the container image
└── Makefile                Entry point for every workflow
```

Run `make` to list every target with a short description.

## Supporting documentation

| Guide | Content |
| --- | --- |
| [Prerequisites](docs/prerequisites.md) | Installation of every tool on Linux and macOS |
| [Path A](docs/path-a-kind-ollama.md), [Path B](docs/path-b-kind-bedrock.md), [Path C](docs/path-c-eks-bedrock.md), [Path D](docs/existing-cluster.md) | Complete implementation guides of the four deployment options |
| [Configuration](docs/configuration.md) | Environment variables, make variables, and how to change them in each option |
| [LLM providers](docs/llm-providers.md) | Models, credentials, and the Amazon Bedrock setup |
| [Notifications](docs/notifications.md) | Slack setup, message format, delivery, and deduplication |
| [Deployment reference](docs/deployment.md) | Container image, Helm chart, RBAC, and AWS infrastructure |
| [Architecture](docs/architecture.md) | Components, evidence plan, limits, and failure handling |
| [Security](docs/security.md) | Trust boundaries, controls, and their limits |
| [Design decisions](docs/design-decisions.md) | Reasons for the main technical choices |
| [Validation](docs/validation.md) | The basis of each result, recorded reports, and areas without validation |
| [Evaluation](docs/evaluation.md) | Evaluation harness, methodology, results, and chaos scenarios |
| [Scenarios](scenarios/README.md) | The fourteen failure scenarios and how to run them |
| [Troubleshooting](docs/troubleshooting.md) | Known problems and their fixes |
| [Development](docs/development.md) | Development setup, checks, CI, and releases |

## Operational limitations

- **State is held in memory.** Queued alerts, running investigations, and the deduplication state are lost when the pod restarts. The agent runs as a single replica.
- **Slack delivery is attempted once.** Keep the console notifier enabled, so that a report whose delivery fails remains in the container log.
- **Reports can be wrong.** Check the evidence before you act, whatever confidence the report states.
- **Read access spans every namespace.** The agent does not separate the tenants of a shared cluster.
- **Local models are slow without a GPU.** The evaluated local model needed 757.5 seconds for an investigation at the median, on a laptop CPU.
- **Two commands need care.** `make aws-down` uninstalls every Helm release in the EKS cluster before it asks for confirmation. `kube-triage eval` creates and deletes namespaces without asking, in the current context unless `--context` or `KUBE_TRIAGE_KUBE_CONTEXT` selects another one.
- **Remediation stays manual.** The agent has no function that applies a fix, opens a pull request, or acknowledges an alert.

The [security guide](docs/security.md) and the [architecture guide](docs/architecture.md#failure-handling) describe the consequences in detail.

## Licence

Released under the [Apache License 2.0](LICENSE). The product logos belong to their owners. The architecture guide lists [their sources](docs/architecture.md#diagram-symbols).
