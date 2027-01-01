# Validation

This page states what has been tested, on which basis, and what has not been tested. [evaluation.md](evaluation.md) describes the evaluation harness and explains every recorded result.

Each result has one of these bases:

- **Preserved evidence.** The repository holds the raw records or the complete report, so that you can check the result.
- **Maintainer-confirmed.** The maintainer ran the setup and confirmed the result. The repository holds no log, screenshot, or report of the run.
- **Simulated tests.** Automated tests in CI that never call a real model. The unit tests also replace the cluster and every endpoint with stubs.
- **Not validated.** No live run is preserved or confirmed.

| Area | Basis | What it shows | What it does not show |
| --- | --- | --- | --- |
| [Live Kubernetes validation](#live-kubernetes-validation) | Preserved evidence | The scenarios and the evidence tools work against a real cluster | The quality of the conclusions of a model |
| [Model evaluation](#model-evaluation) | Preserved evidence | How often a hosted and a local model name the expected category and facts of a known failure | The diagnostic accuracy in production |
| [Simulated model tests in CI](#simulated-model-tests-in-ci) | Simulated tests | The software works from the alert to the end of the investigation | Anything about a real model |
| [Historical release validation](#historical-release-validation) | Maintainer-confirmed, with preserved evidence for two setups | A complete setup worked with an earlier release | That the current release was tested in the same setup |
| [Areas without validation](#areas-without-validation) | Not validated | Nothing | Whether these parts work in a live environment |

## Live Kubernetes validation

For v0.2.0, both model evaluations ran against a real kind cluster. The harness created each failure, waited until it was visible in the cluster, and then ran the same investigation as `kube-triage investigate`. The raw records of every run are preserved in [evaluation/results/v0.2.0](evaluation/results/v0.2.0/).

| Aspect | Recorded result |
| --- | --- |
| Environment | Local kind clusters. The maintainer verified the chaos scenarios with kind 0.33.0, Kubernetes 1.37, containerd 2.3, and Chaos Mesh 2.8.9 on Linux. |
| Scenarios | All 14 scenarios produced the failure that they describe |
| Investigations | 56, of which none ended with an error or a fallback report |
| Objects under investigation | Pods, a Job, a PersistentVolumeClaim, a HorizontalPodAutoscaler, and a Service |

The evaluation starts each investigation itself. It therefore does not cover Alertmanager, the webhook, the queue, or the notifiers. [CI](#simulated-model-tests-in-ci) and the [historical runs](#historical-release-validation) cover the flow from Alertmanager.

## Model evaluation

Two models investigated the fourteen scenarios with prompt v2 and without Prometheus metrics. The table summarises the same preserved records:

| Model | Investigations | Correct category | Key facts named | Median time | 90th percentile | Median tokens |
| --- | --- | --- | --- | --- | --- | --- |
| Hosted: `bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0` | 42, three per scenario | 86% (36/42) | 100% (42/42) | 8.3 s | 12.7 s | 12,282 |
| Local: `ollama:qwen3:4b-instruct`, on a CPU-only laptop with 8 cores | 14, one per scenario | 57% (8/14) | 71% (10/14) | 757.5 s | 996.5 s | 13,984 |

### Method

- **Expected result.** Each scenario defines the acceptable categories and the key facts in its `expected.yaml`.
- **Category.** The reported category must be one of the acceptable categories.
- **Key facts.** The root cause and the summary must contain every key fact, compared as text without regard to case.
- **Alert.** The harness builds the alert itself, without the annotations and the severity of a real alert rule.
- **Metrics.** Neither evaluation had a Prometheus URL, so the two Prometheus tools were not available. The results do not show how much these metrics would help.

### Incorrect classifications

| Scenario | Expected category | Claude Haiku 4.5, three runs | `qwen3:4b-instruct`, one run |
| --- | --- | --- | --- |
| bad-config | `invalid_config` | Correct in all runs | `missing_config` |
| hpa-maxed | `scaling_limit` | Correct in all runs | `unknown` |
| job-failure | `job_failure` | Correct in all runs | `invalid_config` |
| pvc-pending | `storage` | `missing_config` in two runs | Correct |
| backend-partition | `dependency_failure` | `probe_misconfiguration` in one run | `probe_misconfiguration` |
| container-kill | `unknown` | `oom` in all three runs | `probe_misconfiguration` |
| memory-stress | `oom` | Correct in all runs | `dependency_failure` |

Both models chose an acceptable category in every run of the other seven scenarios. The local model also missed key facts in `hpa-maxed`, `no-endpoints`, `container-kill`, and `memory-stress`. [Wrong results](evaluation.md#wrong-results) explains each case.

### Limits of these results

- **Key facts are not a diagnosis.** The score of 100% means that every Haiku report mentions the expected words. In `no-endpoints`, one of these reports concludes that a Deployment is missing, although the cause is a wrong Service selector.
- **The samples are small.** One scenario changes the accuracy by about 7 percentage points. A single run for each scenario says nothing about the consistency of the local model.
- **The failures are known and isolated.** Each scenario has one cause in an otherwise quiet namespace. Real incidents have more symptoms and more noise, and the results do not predict the accuracy there.
- **The models ran separately.** Details such as restart counts differ between the two evaluations.
- **Confidence is no indicator.** Eleven of the twelve reports with a wrong category stated high confidence, and so did all 44 reports with a correct category.

## Simulated model tests in CI

CI never calls a real model. The `fake` provider returns a fixed report with the category `unknown`, so these tests show that the software works and say nothing about the quality of a diagnosis.

| Test | Coverage |
| --- | --- |
| Unit tests | The agent, the tools, redaction, the webhook server, the notifiers, the evaluation harness, the Helm templates, and the scenario files, with stubs for the model, the cluster, and every HTTP endpoint |
| End-to-end test | On a new kind cluster, a failing pod raises an alert, Alertmanager calls the agent in the cluster, and the agent completes the investigation of the `crashloop` scenario |
| Evaluation harness | `make eval` with the `fake` provider for `crashloop` and `job-failure` on a new kind cluster |
| Helm chart | `helm lint` and a schema validation of the rendered manifests with kubeconform |
| Terraform | Format, validation, plan tests with a mocked AWS provider, TFLint, and Checkov. No test contacts AWS. |
| Container image | hadolint and a build of the image |

[development.md](development.md#continuous-integration) lists the workflows.

## Historical release validation

The maintainer ran these setups for v0.1.0. The current release added evidence tools, alert rules, and prompt v2, and no run of these setups with it is preserved or confirmed.

| Setup | Basis | Model | Start of an investigation | Versions |
| --- | --- | --- | --- | --- |
| kind with Ollama | Preserved evidence | `qwen3:4b-instruct` | Automatically, from Alertmanager to the agent in the cluster | kind 0.33.0, Kubernetes 1.37, Ollama 0.40, Docker Engine 29 on Linux |
| kind with Ollama | Maintainer-confirmed | `qwen3:8b` | Automatically, from Alertmanager to the agent in the cluster | The same as above |
| kind with Bedrock through the CLI | Preserved evidence | Claude Haiku 4.5 through `us.anthropic.claude-haiku-4-5-20251001-v1:0` | `kube-triage investigate` on the local machine | kind 0.33.0, Kubernetes 1.37, AWS CLI 2.34 |
| Amazon EKS with Bedrock | Maintainer-confirmed | Claude Haiku 4.5 through EKS Pod Identity | Automatically, from Alertmanager to the agent in the cluster | EKS 1.37, Terraform 1.14, AWS provider 6 |
| An existing cluster with the kube-prometheus-stack, installed with Path D | Maintainer-confirmed | `qwen3:4b-instruct` on an existing Ollama endpoint | Automatically, from the PrometheusRule and the AlertmanagerConfig of the chart | kind 0.33.0, Kubernetes 1.37, kube-prometheus-stack 94.2.1, Prometheus Operator 0.95 |

The delivery of reports to a Slack channel through an incoming webhook is also maintainer-confirmed. The repository holds no screenshot or recording of a Slack message and no log of the EKS run, whose environment was removed after the test.

### Recorded reports

Two complete reports of real models for the `crashloop` scenario are preserved. Both are console output, not Slack messages. They were recorded with prompt v1, so the wording with the current prompt v2 can differ.

- **Ollama.** `qwen3:4b-instruct` wrote [the report in the Path A guide](path-a-kind-ollama.md#watch-the-agent) in 494.2 seconds on a laptop CPU, after an alert from Alertmanager.
- **Amazon Bedrock.** Claude Haiku 4.5 wrote the report below in 8.1 seconds, started with `kube-triage investigate`.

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

Two details differ from the original output. The severity read `none`, which the agent now shows as `not provided` for an investigation without an alert. The third evidence item had a different punctuation mark after `env variables`.

The suggested commands are preserved as the model wrote them. Do not use the `kubectl set env` command with a real connection string, which usually contains a password. Supply sensitive database credentials through a Kubernetes Secret that the Deployment references with `secretKeyRef`, not as a plaintext environment value or a command-line argument.

## Areas without validation

No live result is preserved or confirmed for these areas:

- **Other providers.** Simulated tests cover the Anthropic API and OpenAI compatible endpoints.
- **Other Claude models.** [llm-providers.md](llm-providers.md#models) lists them as alternatives to Claude Haiku 4.5.
- **Accuracy of `qwen3:8b`.** The maintainer confirmed a run with this model, but it was not part of the evaluation.
- **Metrics in the evaluation.** Neither evaluation had access to Prometheus.
- **Amazon EKS with the current release.** The maintainer-confirmed run used v0.1.0.
- **Node failures.** Simulated tests cover the rules and the evidence for nodes that are not ready or under pressure.
- **Webhook token and NetworkPolicy.** Simulated tests cover the token check and the rendered manifests.
- **Load.** The behaviour under many simultaneous alerts, a full queue, or continuous operation has not been measured.
- **Other platforms.** macOS and the arm64 image. The preserved and confirmed runs used Linux.
- **Other Kubernetes versions.** The preserved and confirmed runs used Kubernetes 1.37. The chart accepts version 1.29 or later.
- **Terraform state in Amazon S3.** The configuration is documented but was not part of a confirmed run.
