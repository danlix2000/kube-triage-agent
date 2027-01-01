# Architecture

kube-triage-agent is a single Python process. It receives alerts from Alertmanager over HTTP, investigates each alert with a [LangGraph](https://langchain-ai.github.io/langgraph/) agent that reads the cluster through read-only tools, and passes the report to notifiers. It keeps no database: every investigation starts from the live state of the cluster. [design-decisions.md](design-decisions.md) explains why it is built this way.

## Components

![System architecture: Prometheus and Alertmanager detect a failure and call the webhook of the agent, which collects evidence through the Kubernetes API with read-only tools, redacts it, works with one selected model provider, and sends a report to Slack, where an engineer reviews it and applies the fix](images/architecture.png)

The green area marks the read-only investigation boundary. Everything inside it runs in the agent pod with a service account that cannot change the cluster. The model provider and Slack are outside this boundary. Evidence and reports pass pattern-based redaction before they cross it, which reduces the exposure of secrets but does not rule it out. [security.md](security.md) describes each boundary and the limits of its controls.

| Component | Code | Responsibility |
| --- | --- | --- |
| CLI | [cli.py](../src/kube_triage_agent/cli.py) | The `kube-triage` command: `serve`, `investigate`, `inspect`, `eval`, and `version` |
| Webhook server | [server.py](../src/kube_triage_agent/server.py) | Validates Alertmanager payloads, deduplicates alerts, queues them, runs the workers, and exposes probes and metrics |
| Agent | [agent/](../src/kube_triage_agent/agent) | The LangGraph graph, the deterministic evidence plan, the tools that the model may call, the report parser, and the fallback report |
| Kubernetes tools | [k8s/](../src/kube_triage_agent/k8s) | Read-only calls through the official Kubernetes Python client, each returning a compact model or an error result |
| Prometheus tools | [prometheus.py](../src/kube_triage_agent/prometheus.py) | Instant queries for container memory and restarts |
| Redaction and evidence size limits | [redact.py](../src/kube_triage_agent/redact.py), [tool_output.py](../src/kube_triage_agent/tool_output.py) | Replaces known secret formats in tool results and limits the size of each result |
| LLM providers | [llm/](../src/kube_triage_agent/llm) | Builds a LangChain chat model for the provider in `LLM_PROVIDER` |
| Prompts | [prompts/](../src/kube_triage_agent/prompts) | Versioned prompt templates |
| Notifiers | [notify/](../src/kube_triage_agent/notify) | Console and Slack delivery of the report |
| Logging | [logs.py](../src/kube_triage_agent/logs.py) | JSON log lines with the investigation ID on every line |
| Evaluation | [evaluation/](../src/kube_triage_agent/evaluation) | `kube-triage eval`: applies each scenario with kubectl, waits for its failure, runs the agent graph with each model, scores the reports, and writes the results, as [evaluation.md](evaluation.md) describes |

## Sequence of an investigation

![Investigation workflow: alert intake with validation, deduplication, and a queue, then the LangGraph nodes parse_alert, gather_evidence, investigate, and report with redaction, limits, and a fallback report, then delivery to Slack and a change controlled by an engineer](images/investigation-workflow.png)

1. An alert fires after its condition holds for 1 minute. Alertmanager waits another 10 seconds to group alerts, then calls the webhook.
2. The webhook server validates the payload, skips resolved alerts and duplicates, queues the other alerts, and answers `202 Accepted` with an outcome for each alert.
3. A worker takes the alert from the queue. `parse_alert` normalises it into an incident, and `gather_evidence` reads the evidence for this type of alert from the Kubernetes API and, when it is configured, from Prometheus.
4. [Redaction and evidence size limits](#redaction-and-evidence-size-limits) apply to the tool results before they enter the conversation with the model.
5. In `investigate`, the model reads the alert and the evidence and may call more read-only tools, within the limits below.
6. In `report`, the model writes the report as JSON. The agent validates it, asks once more when it is invalid, and otherwise builds the fallback report.
7. The agent redacts every string of the report and passes it to the notifiers.

## Alert rules and routing

[deploy/monitoring/alert-rules.yaml](../deploy/monitoring/alert-rules.yaml) defines the demo alert rules as a PrometheusRule. Each fires after its condition holds for 1 minute:

| Alert | Fires when | Severity |
| --- | --- | --- |
| `ContainerCrashLooping` | A container restarted in the last 10 minutes and is not running, or has been in `CrashLoopBackOff` within the last 5 minutes | `critical` |
| `ContainerOOMKilled` | A container was terminated with `OOMKilled` and restarted within the last 10 minutes | `warning` |
| `ContainerImagePullFailing` | A container is waiting with `ErrImagePull` or `ImagePullBackOff` | `warning` |
| `PodNotReady` | A container in a pending or running pod is not ready for any other reason | `warning` |
| `PersistentVolumeClaimPending` | A PersistentVolumeClaim that a pod uses is `Pending` | `warning` |
| `JobFailed` | A Job has the `Failed` condition, for example after reaching its backoff limit | `warning` |
| `HorizontalPodAutoscalerMaxedOut` | A HorizontalPodAutoscaler runs at its maximum replicas, and its minimum differs from its maximum | `warning` |
| `ServiceWithoutReadyEndpoints` | A Service other than an `ExternalName` Service has no ready endpoint | `critical` |
| `NodeNotReady` | A node that is not cordoned is not ready | `critical` |
| `NodeUnderPressure` | A node that is not cordoned reports `MemoryPressure`, `DiskPressure`, or `PIDPressure` | `warning` |

Every alert carries the labels `severity` and `triage: enabled`, the annotations `summary` and `description`, and the labels that name its object: `namespace`, `pod`, and `container` for a container, `namespace` and `persistentvolumeclaim`, `job_name`, `horizontalpodautoscaler`, or `service` for the other namespaced objects, and `node` for a node. Each rule aggregates its series to these labels, so the alerts never carry the `pod` label of kube-state-metrics, which exports the metrics. Objects in the `kube-system` and `monitoring` namespaces are excluded.

kube-state-metrics does not name the Service of an EndpointSlice, so `ServiceWithoutReadyEndpoints` takes the name of the Service from the name of the slice: the Service name with the suffix that the EndpointSlice controller generates, or without a suffix for the `kubernetes` Service. It needs the EndpointSlice metrics of kube-state-metrics, which the kube-prometheus-stack enables by default.

Alertmanager, configured in [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml), sends every alert labelled `triage: enabled` to the agent and every other alert to a `null` receiver:

```text
http://kube-triage-agent.kube-triage.svc.cluster.local:8080/webhook/alertmanager
```

It also notifies the agent when an alert resolves, and retries deliveries that fail. Any alert rule in the cluster can use the agent by adding the label `triage: enabled`. [notifications.md](notifications.md#repeated-alerts-deduplication-and-cooldown) explains how the grouping and repeat timers of the route and the cooldown of the agent decide how often an alert is investigated.

## The webhook server

`kube-triage serve` runs the server with uvicorn. It listens on `127.0.0.1:8080` by default and on `0.0.0.0:8080` in the container.

| Method and path | Purpose |
| --- | --- |
| `POST /webhook/alertmanager` | Receives an Alertmanager webhook payload. Answers `202 Accepted` at once and investigates in the background. |
| `GET /healthz` | Liveness probe. Answers `200` while the process serves requests. |
| `GET /readyz` | Readiness probe. Answers `200` while the investigation workers run and `503` otherwise. |
| `GET /metrics` | Prometheus metrics in the text exposition format |

The webhook validates the payload against the Alertmanager webhook format, version 4. A payload with a missing field, an unknown alert status, an alert without an `alertname` label, or an invalid timestamp is rejected with `422`, and none of its alerts are processed. A valid payload gets a `202` response that states what happened to each alert:

```json
{
  "alerts": [
    {
      "alert_name": "ContainerCrashLooping",
      "fingerprint": "d0f1f352d918a6d4",
      "outcome": "queued",
      "investigation_id": "5b0e0c4f2d9a4a3f9c1e7d2b8a6f4c3e"
    }
  ]
}
```

| Outcome | Meaning |
| --- | --- |
| `queued` | The alert waits for a free worker. Its investigation ID appears on every log line of the investigation and in the report. |
| `resolved` | The alert is resolved. It is logged and skipped. |
| `duplicate` | An alert with the same fingerprint was queued within the cooldown, so it is skipped. |
| `queue_full` | 100 alerts already wait for a worker. The alert is dropped and not remembered. The answer is still `202`, so Alertmanager does not retry the delivery. It sends the alert again when its group changes or after its repeat interval. |

At most `KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS` investigations run at the same time, 2 by default. A local model on a CPU serves one request at a time, so a higher limit mostly helps with hosted models. When `WEBHOOK_TOKEN` is set, the webhook requires the header `Authorization: Bearer <token>` and answers `401` without it, as [deployment.md](deployment.md#webhook-token) shows. The probes and the metrics need no token.

## The agent

The agent is a LangGraph graph with four nodes that run in order.

### parse_alert

Normalises an Alertmanager alert into an incident with the alert name, status, severity, namespace, pod, container, labels, annotations, start time, and fingerprint. When the alert has no fingerprint, the agent computes the one that Alertmanager assigns to the label set. An investigation started with `kube-triage investigate` has no alert, so its severity is `not provided`. Its `--label` option adds labels such as `job_name=backup` or `node=worker-1`, so that a manual investigation of an object other than a pod gathers the same evidence as the matching alert.

The incident names the object that the alert is about, as [gather_evidence](#gather_evidence) decides it. The report, the Slack message, and the log name that object, such as `Job demo/invoice-export` or `Node kube-triage-worker`, and leave out the container label of an alert about an object other than a pod, which names the container of kube-state-metrics.

### gather_evidence

Calls the relevant tools without the model, so that even a weak model receives the core facts. The plan depends on what the alert is about: a pod, another object, or a namespace.

**Alerts about other objects.** When a label of the alert names an object other than a pod, the agent gathers the evidence of that object instead. The label counts when the alert has no `pod` label, or when the alert is one of the known alerts about that object. A known alert counts even with a `pod` label, because the standard alerts of the kube-prometheus-stack that do not aggregate their series, such as `KubeJobFailed`, `KubeHpaMaxedOut`, `KubeDeploymentReplicasMismatch`, and `KubeNodeNotReady`, carry the `pod`, `container`, and `service` labels of the kube-state-metrics pod that exports the series. On the demo cluster, `KubeJobFailed` arrives with `pod=kube-prometheus-stack-kube-state-metrics-...` next to `job_name` and the namespace of the Job, and a test keeps that label set. The `node` label counts for the known node alerts, and for any other alert without a pod label whose labels name no other object. The `service` label comes last, because it also names the Service through which Prometheus scrapes a target, such as `kube-prometheus-stack-kubelet` on `CPUThrottlingHigh`, which stays a pod alert.

| Label | Known alerts, from this project and the kube-prometheus-stack | Evidence |
| --- | --- | --- |
| `job_name` | `JobFailed`, `KubeJobFailed`, `KubeJobNotCompleted` | Job status with its failed pods and the last lines of their logs, the CronJob that created the Job, and warning events of the namespace |
| `cronjob` | None | CronJob status, the status of its most recent failed Job, and warning events of the namespace |
| `horizontalpodautoscaler` | `HorizontalPodAutoscalerMaxedOut`, `KubeHpaMaxedOut`, `KubeHpaReplicasMismatch` | Autoscaler status and warning events of the namespace |
| `persistentvolumeclaim` | `PersistentVolumeClaimPending`, `KubePersistentVolumeFillingUp`, `KubePersistentVolumeInodesFillingUp` | PersistentVolumeClaim status with its StorageClass and events, and warning events of the namespace |
| `deployment` | `KubeDeploymentReplicasMismatch`, `KubeDeploymentRolloutStuck`, `KubeDeploymentGenerationMismatch` | Rollout history, the autoscalers of the Deployment, and warning events of the namespace |
| `statefulset` | `KubeStatefulSetReplicasMismatch`, `KubeStatefulSetGenerationMismatch`, `KubeStatefulSetUpdateNotRolledOut` | The autoscalers of the StatefulSet and warning events of the namespace |
| `service` | `ServiceWithoutReadyEndpoints` | The selector, ports, and endpoints of the Service with the number of pods that its selector matches, the status and events of the first pod that is not ready, and warning events of the namespace |
| `node` | `NodeNotReady`, `NodeUnderPressure`, `KubeNodeNotReady`, `KubeNodeUnreachable`, `KubeNodePressure`, `KubeNodeEviction`, `KubeNodeReadinessFlapping`, `KubeletTooManyPods` | Node conditions and node events |

**Pod alerts.** Every other alert with a pod gets the pod status, the pod events, the container logs, and the owner workload. The logs of the previous container instance are added when the container has restarted. Further tools depend on the alert name and on symptoms in the pod status and the logs:

| Alert or symptom | Additional evidence |
| --- | --- |
| `ContainerCrashLooping` or `KubePodCrashLooping`, `ContainerImagePullFailing` or `KubeContainerWaiting`, an image pull failure, or any other alert with a pod | Rollout history of the Deployment of the pod |
| A pod that a Job runs | Job status with its failed pods and the last lines of their logs |
| `ContainerOOMKilled` or an `OOMKilled` termination | Node conditions, node events, and container memory from Prometheus |
| A pod that was evicted from its node | Node conditions and node events |
| A container that has restarted | Container restart rate from Prometheus |
| `PodNotReady` or `KubePodNotReady` | The Services that select the pod, with their ready endpoints |
| A log line about a failed connection, such as `connection refused`, `no such host`, or `bad address` | Every Service of the namespace with its ready endpoints, Services without ready endpoints first |
| A pod in the `Pending` phase | Up to three PersistentVolumeClaims of the pod, and warning events of the namespace, which record scheduling, volume, and quota problems |
| An alert without a pod | Warning events of the namespace |

The `Kube` pod alerts are the standard pod alerts of the kube-prometheus-stack, so they get the same evidence as the matching triage rules of this project.

### investigate

A bounded tool-calling loop. The model sees the alert and the gathered evidence and can call any of the [evidence tools](#evidence-tools) for more detail, such as the endpoints of a Service that the logs name or the status of a Job. The namespaced tools use the namespace of the alert, which the model cannot change. The two node tools read cluster-scoped objects, so they accept any node name. [security.md](security.md#namespace-scope) describes the limits of this scope. The loop ends when the model answers without a tool call or when a limit is reached:

| Limit | Default | Setting |
| --- | --- | --- |
| Model turns | 5 | `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` |
| Total time of the loop | 900 seconds for Ollama, 300 seconds for hosted providers | `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` |
| Time of one model request | 900 seconds for Ollama, 300 seconds for hosted providers | `LLM_TIMEOUT_SECONDS` |
| Tool calls per model turn | 5 | |
| Size of the conversation | 15,360 characters for Ollama with the default context window of 8192 tokens, 40,000 characters for hosted models | `LLM_CONTEXT_WINDOW` |

A model request that exceeds the remaining time is cancelled, so the time limit holds even when the model does not answer. Model requests run as tasks on an event loop in a thread of their own, and cancelling a task closes its HTTP connection for Ollama, Anthropic, and OpenAI compatible endpoints. Ollama then stops generating, so the next request, such as the request for the report, does not wait behind the abandoned one. The Bedrock client has no such connection to close: the agent stops waiting, and the abandoned request ends in the background at its own timeout. Tool output is shortened to the room left in the conversation, so the conversation never outgrows the context window of the model.

### report

Asks the model for the report as JSON in the same conversation, so that a local model can reuse what it has already processed. The report is requested after the loop ends, so its one or two requests add to the time limit of the loop, each for up to `LLM_TIMEOUT_SECONDS`. If the reply cannot be parsed or validated, the agent retries once and tells the model what was wrong. If the second reply also fails, or the model cannot be reached, the agent builds a report from the raw evidence, as [Failure handling](#failure-handling) describes.

| Field | Content |
| --- | --- |
| `summary` | What is failing and why, in one or two sentences |
| `probable_root_cause` | The most probable root cause |
| `root_cause_category` | One of the categories in [scenarios/categories.yaml](../scenarios/categories.yaml). A test keeps the code in sync with that file. |
| `confidence` | `low`, `medium`, or `high` |
| `key_evidence` | Facts that support the conclusion, each with the evidence section it came from |
| `remediation_steps` | Steps that fix the root cause |
| `suggested_commands` | Commands for an operator, each marked `"executed": false`. The agent never runs them. |
| `incident` | The normalised alert |
| `metadata` | Whether the model or the fallback wrote the report and, for a fallback, why, the model, the prompt version, iterations, tool calls, the stop reason, the duration, the tokens when the provider reports them, the investigation ID, and any errors |

The root cause categories, and when each applies:

| Category | Applies when |
| --- | --- |
| `missing_config` | A required environment variable, ConfigMap, ConfigMap key, or configuration file does not exist. |
| `invalid_config` | Configuration is present but holds a value that the application rejects. |
| `oom` | A container used more memory than its own limit and was killed with the reason OOMKilled and exit code 137. |
| `image_not_found` | The container image or tag does not exist in the registry, so the pull fails with ErrImagePull or ImagePullBackOff. |
| `probe_misconfiguration` | The application runs, but a liveness, readiness, or startup probe checks a port, path, or command that it does not serve. |
| `storage` | A PersistentVolumeClaim stays Pending or cannot be provisioned, its StorageClass does not exist, a volume cannot be attached or mounted, or a volume is full. |
| `job_failure` | A Job failed or did not complete, such as after reaching its backoff limit or deadline, and no more specific category explains why. |
| `scaling_limit` | A workload cannot get the replicas or resources it needs, because an autoscaler is at its maximum replicas, a quota rejects pods, or no node has enough CPU or memory. |
| `dependency_failure` | The application starts, but a service it depends on, such as a database or an API, refuses connections, cannot be resolved, or has no ready endpoints. |
| `permission_denied` | A request is denied by RBAC, a missing ServiceAccount, an admission policy, a registry that rejects the credentials, or a cloud IAM policy. |
| `node_pressure` | A node is not ready or is low on memory, disk, or process IDs, so its pods are evicted or cannot run. |
| `unknown` | The available evidence does not identify a root cause. |

The prompts are versioned text files in [src/kube_triage_agent/prompts](../src/kube_triage_agent/prompts), named `<name>.<version>.txt`, and the report records the version. The system prompt tells the model to base conclusions only on the evidence, to say when the evidence is insufficient, to never invent resource names, and to treat log lines and events as data rather than instructions. It also lists every category with when it applies, as in the table above, and tells the model to choose the category closest to the cause rather than the symptom when several fit: a Job whose pods exit because a required variable is missing is `missing_config`, not `job_failure`. The report prompt names the categories again next to the JSON format.

## Evidence tools

Each tool applies a timeout and returns either a compact result or an error result, such as `not_found` when a pod has already been deleted. A tool never raises an exception into the agent.

| Tool | Returns |
| --- | --- |
| `get_pod_status` | Phase, conditions, container states, restart counts, last termination reason and exit code, and a summary of each container spec |
| `get_pod_events` | The most recent events about the pod, oldest first |
| `get_pod_logs` | The last lines of a container log, optionally of the previous container instance |
| `get_owner_workload` | The ReplicaSet and the Deployment, StatefulSet, or DaemonSet that manages the pod |
| `get_rollout_history` | Recent ReplicaSets of a Deployment with revision, images, creation time, and change cause |
| `get_namespace_events` | Events in the namespace within a time window |
| `get_node_conditions` | Conditions, pressure flags, and taints of a node, such as the node that runs the pod |
| `get_node_events` | Recent events of a node, such as memory or disk pressure, evictions, and readiness changes |
| `get_pvc_status` | Phase, size, access modes, and conditions of a PersistentVolumeClaim, its StorageClass, and its events |
| `get_job_status` | Progress, limits, and conditions of a Job, its events, and its most recent failed pods with their exit codes and the last lines of their logs |
| `get_cronjob_status` | Schedule of a CronJob, when it was last scheduled and last succeeded, and its most recent Jobs with their results |
| `get_autoscaler_status` | Current and desired replicas, replica limits, metrics with their targets and current values, and conditions of a HorizontalPodAutoscaler, or of every autoscaler in the namespace |
| `get_service_endpoints` | Selector and ports of a Service, the number of pods that its selector matches, and its ready, not ready, and terminating endpoints from its EndpointSlices, or the endpoint counts of every Service in the namespace. When the selector matches no pod, the values that the pods of the namespace have for its keys show a selector that names the wrong value. |
| `get_container_memory` | Current and peak working set memory of each container compared to its limit, from Prometheus |
| `get_container_restarts` | Total restarts and the restart rate of each container, from Prometheus |

The Prometheus tools exist only when `KUBE_TRIAGE_PROMETHEUS_URL` is set. The container spec summary lists environment variables by name and source only, such as `secretKeyRef`, and never collects their values. The pod status also lists the labels of the pod and the PersistentVolumeClaims that its volumes use.

When a lookup that adds to a result fails, such as the StorageClass of a claim or the pods of a Job, the result holds the error of that lookup and keeps everything else. The Job tool reads the logs of at most three failed pods, the newest first, with 20 lines each, and cuts each log to a quarter of the output limit. The node events come from every namespace, because a node is not namespaced and its events are recorded in the `default` namespace.

## Redaction and evidence size limits

The agent redacts tool results and limits each one to `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS`, 8000 characters by default, before they enter a prompt. Container logs are an exception to this order: the agent first shortens them to their most recent lines and then redacts them. A secret whose beginning was cut off, such as a private key without its first line, can therefore pass.

Redaction replaces these values with `[REDACTED]`:

- Private key blocks
- JSON Web Tokens, including Kubernetes service account tokens
- Authorization headers and bearer tokens
- AWS access key IDs, GitHub tokens, Slack tokens and webhook URLs, and LLM provider API keys
- Passwords in URLs and connection strings, such as `postgres://user:password@host`
- Values of keys that name a secret, such as `password`, `token`, `api_key`, or `client_secret`, in key=value, YAML, and JSON form

Every string of the report is redacted again before a notifier receives it, and every log message before it is written. The rules are defined in [redact.py](../src/kube_triage_agent/redact.py) and can be extended with `Redactor.extend`. They recognise known formats only, so redaction reduces the exposure of secrets but does not rule it out. [security.md](security.md#redaction-and-its-limits) lists what can pass.

## Data flow

| Data | Source | Destination |
| --- | --- | --- |
| Alert labels and annotations | Alertmanager | The agent, in memory, then the model and the report, redacted |
| Pod status, events, logs, workloads, Jobs, CronJobs, autoscalers, volume claims, StorageClasses, Services, EndpointSlices, and node conditions | Kubernetes API, read with get and list | The agent, in memory, then the model, redacted and within the evidence size limits |
| Memory and restart metrics | Prometheus HTTP API | The agent, in memory, then the model, redacted and within the evidence size limits |
| Prompts with the redacted evidence | The agent | The selected LLM provider: the Ollama endpoint, Amazon Bedrock, the Anthropic API, or an OpenAI compatible endpoint |
| The report, redacted | The model and the agent | The container log through the console notifier, and Slack |
| Fingerprints of queued alerts | The webhook server | Memory only, forgotten after the cooldown or a restart |
| Metrics of the agent | The webhook server | Prometheus, through the ServiceMonitor |

With an Ollama endpoint on your machine and the console notifier, no evidence leaves your machine. With Bedrock and a `us.` inference profile, Amazon Bedrock processes the evidence in one of several US regions. The Slack notifier sends each report to Slack, whichever provider writes it. The agent does not read Secrets through the Kubernetes API, does not collect the values of environment variables from a specification, and stores nothing on disk. Logs, events, and other evidence can still contain a secret, as [security.md](security.md#secrets) describes.

## Logging and metrics

The server writes one JSON object per line to stderr, and the console notifier writes reports to stdout. Every line has the fields `time`, `level`, `logger`, `message`, and `investigation_id`, plus fields specific to the message, such as `alert_name` and `fingerprint`. Lines outside an investigation, such as the startup and request lines, have `null` as the investigation ID. Messages are redacted before they are written. The requests of `/healthz`, `/readyz`, and `/metrics`, which the probes and Prometheus send every few seconds, are not logged.

```json
{"time": "2026-11-30T13:05:12.418+00:00", "level": "info", "logger": "kube_triage_agent.server", "message": "Investigation completed", "investigation_id": "5b0e0c4f2d9a4a3f9c1e7d2b8a6f4c3e", "alert_name": "ContainerCrashLooping", "target": "demo/payments-api-7fd767d755-fxhq5", "fingerprint": "d0f1f352d918a6d4", "root_cause_category": "missing_config", "confidence": "high", "generated_by": "llm", "stop_reason": "model_finished", "duration_seconds": 41.7}
```

| Metric | Type | Labels | Description |
| --- | --- | --- | --- |
| `kube_triage_alerts_received_total` | Counter | `outcome` | Alerts received, by the outcomes of the webhook |
| `kube_triage_investigations_total` | Counter | `result` | Investigations that `completed` with a report or `failed` with an error |
| `kube_triage_investigation_duration_seconds` | Histogram | | Duration of each investigation, including the model requests |
| `kube_triage_llm_tokens_total` | Counter | `type` | `input` and `output` tokens, counted when the provider reports them |

Ollama, Anthropic, Bedrock, and OpenAI report token counts. Some other OpenAI compatible servers do not. An investigation that fell back to the evidence-based report still counts as completed.

## Failure handling

The agent always tries to deliver a report, and a failed investigation or notification does not stop the server.

| Failure | Behaviour |
| --- | --- |
| Invalid configuration at startup | The process exits with `Invalid LLM configuration` or `Invalid server configuration` and names the variable. In Kubernetes, the pod shows `CrashLoopBackOff`. |
| Invalid webhook payload | `422`, and no alert of the payload is processed |
| Missing or wrong bearer token | `401` |
| More than 100 queued alerts | The alert gets the outcome `queue_full` and is not remembered. Alertmanager sends an alert that still fires again when its group changes or after its repeat interval. |
| The pod of the alert no longer exists | The tools return `not_found`, and the report says so |
| A Kubernetes or Prometheus request fails or times out | The tool returns an error result that the model sees. A failed connection to the Kubernetes API is retried once. Without `KUBE_TRIAGE_PROMETHEUS_URL`, the metrics are skipped. |
| The model returns a report that is not valid JSON | One retry that tells the model what was wrong |
| The model cannot be reached, fails twice, or exceeds the time limit | The report is built from the raw evidence, with `Generated by fallback`, the category `unknown`, low confidence, and the errors listed at the end. When the connection to the model failed, the summary says how to fix it: for Ollama, check the endpoint and, on Linux with kind, run `make ollama-bridge`. |
| The investigation loop reaches its turn or time limit | The loop stops, records the stop reason, and the report is written from what was gathered |
| An investigation raises an unexpected error | The log shows `Investigation failed`, and `kube_triage_investigations_total{result="failed"}` grows. The alert still counts as investigated, so it is a duplicate until the cooldown ends. |
| A notifier fails | The log shows `Notification failed`, and the other notifiers still run. The agent does not send the report again, as [notifications.md](notifications.md#delivery-failures) describes. |
| The agent pod restarts | Running investigations, queued alerts, and the deduplication state are lost, and the log states how many investigations were abandoned. Alertmanager repeats an alert that keeps firing after its repeat interval. |
| Alertmanager cannot reach the agent | Alertmanager logs the failed delivery and retries it |

## Diagram symbols

The diagrams use these symbols:

| Symbols | Source |
| --- | --- |
| Amazon Bedrock, Amazon EKS, and the other AWS services | [AWS Architecture Icons](https://aws.amazon.com/architecture/icons/) |
| Kubernetes, Prometheus, and Helm | [CNCF artwork](https://github.com/cncf/artwork) |
| Kubernetes resources, such as pods and the API server | [Kubernetes community icons](https://github.com/kubernetes/community/tree/master/icons) |
| kind | [kind repository](https://github.com/kubernetes-sigs/kind) |
| LangGraph and LangChain | [LangChain documentation](https://github.com/langchain-ai/docs) |
| Ollama | [Ollama repository](https://github.com/ollama/ollama) |
| FastAPI, Python, Slack, Terraform, Claude, and OpenAI | [gilbarbara/logos](https://github.com/gilbarbara/logos) |
| Generic line symbols | [Lucide](https://lucide.dev) |

The logos are trademarks of their owners. Their use identifies the products and implies no endorsement. The diagrams were created with [draw.io](https://www.drawio.com).
