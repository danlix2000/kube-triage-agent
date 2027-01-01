# Design decisions

Each entry records one decision in a short architecture decision record: the context, the decision, and its consequences. [architecture.md](architecture.md) describes how the pieces fit together.

## Read-only by design

**Context.** An agent that can change the cluster can make an incident worse, and its input includes log lines and events that anyone who runs a workload can write. A log line that reads like an instruction must never turn into an action.

**Decision.** The agent only reads. Its ClusterRole allows `get`, `list`, and `watch` on the resources that the evidence tools read, such as pods, pod logs, events, nodes, workloads, Jobs, autoscalers, volume claims, and Service endpoints, as [deployment.md](deployment.md#rbac) lists, and nothing else: no Secrets, no exec, no port-forward, no writes. The code calls only read methods of the Kubernetes client, and a [static test](../tests/test_read_only.py) fails on any method name that creates, patches, replaces, deletes, connects, or reads Secrets. Suggested commands in the report are plain text marked `"executed": false`. The namespaced tools use the namespace of the alert, the node tools read only nodes and their events, and the system prompt tells the model to treat logs and events as data.

**Consequences.** A human applies every fix. `make rbac-check` checks the permissions on the kind cluster, and a chart test checks them on the rendered manifests. The ClusterRole covers every namespace, so the agent does not separate tenants. On a workstation, the agent uses the kubeconfig credentials of the operator, and only its code keeps it read-only. [security.md](security.md) describes these limits. Automated remediation, if added, has to go through a reviewed change such as a pull request, never through the agent's own credentials.

## Deterministic evidence gathering before the agent loop

**Context.** Small local models often skip tool calls, call the wrong tool, or stop after the first result. A report that depends on the model asking the right questions is only as good as the weakest model.

**Decision.** The `gather_evidence` node calls the relevant tools in code, before the model sees anything. Every pod alert gets the pod status, events, logs, and owner workload, and the alert name and the symptoms in the pod status and logs add the rollout history, the Job, the volume claims, the Services, node conditions and events, or Prometheus metrics. An alert about a Job, an autoscaler, a volume claim, a workload, or a node gets the evidence of that object instead, as [architecture.md](architecture.md#gather_evidence) lists. The model starts with these facts and calls tools only for more detail.

**Consequences.** Even a weak model sees the facts that usually decide the root cause, and a strong model can need no tool call at all: the [recorded report](validation.md#recorded-reports) of Claude Haiku 4.5 took one model turn and no tool calls. The cost and the duration of an investigation are predictable. When the model fails completely, the same evidence still produces a fallback report.

## Redaction before any LLM call

**Context.** Logs, events, and container specs can contain passwords, tokens, and connection strings. Hosted models are external services, and even a local model should not see more than it needs.

**Decision.** Tool results pass through the redactor and are limited in size before they reach a model. Container logs are shortened to their most recent lines before they are redacted. The redactor removes private keys, JSON Web Tokens, bearer tokens, cloud and provider keys, Slack webhook URLs, passwords in URLs, and the values of keys that name a secret. Container specs list environment variables by name and source, without the values in the specification. Every string of the report and every log message is redacted again.

**Consequences.** A complete secret in a known format is removed from a log line before it reaches the model, the report, or the log of the agent. The rules are regular expressions, so they can miss a secret in an unusual format or one whose beginning was cut off, and they can remove a harmless value, as [security.md](security.md#redaction-and-its-limits) describes. `Redactor.extend` adds rules for formats specific to an organisation.

## Bounded iterations

**Context.** An unbounded agent loop can run for a long time, repeat the same tool call, or grow its conversation beyond the context window of the model. That costs money with hosted models, blocks a worker with local models, and delays the report during an incident.

**Decision.** The investigation loop stops after 5 model turns or when its time budget runs out, whichever comes first. The budget is 900 seconds with Ollama, because a local model on a CPU can need minutes for one request, and 300 seconds with hosted providers. A model request that reaches its limit is cancelled. For Ollama, this closes the connection, so the model server does not keep working on a request that nobody waits for. Each model turn may call at most 5 tools, each model request has its own timeout, and the conversation is capped at 40,000 characters for hosted models and at a size derived from the context window for Ollama. Tool output is shortened to the room that is left.

**Consequences.** Every investigation ends in bounded time and at a bounded cost, at most about 85,000 input tokens with the defaults. The time budget covers the loop. The report needs one or two further model requests, each within its own timeout. The report records why the loop stopped. An investigation that needs more depth stops at the limit, and the limits can be raised with `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS`.

## Pluggable LLM providers with a local default

**Context.** Teams differ in which model providers they may use, and many cannot send cluster data to a hosted model at all. A project that needs an API key before it does anything is hard to try.

**Decision.** `LLM_PROVIDER` selects the model through LangChain chat models: Ollama, Amazon Bedrock, the Anthropic API, any OpenAI compatible endpoint, or a fake model for tests. Ollama with a small open model is the default, so the project runs without an account and, with the console notifier, without sending data to an external service.

**Consequences.** The rest of the agent does not depend on the provider. The quality of the reports does: in the [recorded evaluation](evaluation.md#results), the small local model chose a correct category less often than the hosted model. Deterministic evidence gathering, a JSON retry, and a fallback report limit the effect of a weak model. The fake provider lets CI and the end-to-end test run the whole path from alert to report without a model.

## Claude Haiku 4.5 as the default Bedrock model

**Context.** New AWS accounts often have a tokens-per-minute quota of zero for the newest Claude models, which blocks every call until AWS raises it. A default that fails on a fresh account makes the first experience with Bedrock a quota request.

**Decision.** The `bedrock` provider and the EKS deployment default to Claude Haiku 4.5 through the `us.` inference profile, which has a quota above zero on most accounts. Claude Haiku 5.5 is an alternative for accounts with a quota for it. Switching takes one variable locally and two Terraform variables on EKS.

**Consequences.** Most accounts can call the default model without a quota request. Claude Haiku 4.5 needs the Anthropic use case form once per account, and it is an older model, so its lifecycle status needs a check from time to time. Tests keep the defaults of the code, the Helm values, and the Terraform variables in sync.

## The Python client instead of kubectl

**Context.** Many agents run kubectl in a shell and let the model write the command line. That gives the model the full power of the credentials, invites command injection through alert content, and needs a parser for human-readable output.

**Decision.** The tools use the official Kubernetes Python client with explicit, typed read calls, each with a timeout. Each tool returns a compact model with only the fields that matter for triage, or an error result such as `not_found`. The image contains no kubectl binary and no shell is ever invoked.

**Consequences.** The model can only call the tools that the code defines, with typed arguments. Results are compact, which keeps small context windows usable. A new kind of evidence needs a new tool in code rather than a new command line.

## Opt-in ConfigMap access

**Context.** ConfigMaps often explain a failure, but they are also a common place for credentials that should have been Secrets, such as connection strings with passwords. Read access to every ConfigMap in every namespace is a broad permission.

**Decision.** The ClusterRole excludes ConfigMaps unless `rbac.readConfigMaps` is set to `true`. The built-in tools never read ConfigMaps. They see which ConfigMap a container references, through the names in the container spec, and the error that the application logs.

**Consequences.** The default permissions stay minimal, and the `bad-config` scenario is still diagnosed from the application log and the ConfigMap reference. A deployment that adds a tool which reads ConfigMaps enables the value explicitly. Redaction, with its [limits](security.md#redaction-and-its-limits), is then the only control for the credentials in a ConfigMap.

## Deduplication with a cooldown

**Context.** Alertmanager repeats alerts that keep firing, and a flapping alert fires again and again. Investigating each delivery wastes model time and money, and floods the Slack channel with the same report.

**Decision.** The server remembers the fingerprint of each queued alert for 30 minutes and skips an alert with the same fingerprint within that time. The fingerprint is the one that Alertmanager computes from the labels, so it identifies the same alert on the same pod. Resolved alerts are never investigated. An alert dropped because the queue is full is not remembered, so its next delivery is queued.

**Consequences.** A persistent incident produces one report when it starts and at most one more per repeat interval, when Alertmanager repeats it after the cooldown. The state lives in memory, so the chart runs a single replica, and a restart forgets it. [notifications.md](notifications.md#repeated-alerts-deduplication-and-cooldown) shows the cases in detail.

## EKS Pod Identity instead of access keys

**Context.** The agent on EKS needs AWS credentials to call Bedrock. Access keys in a Kubernetes Secret never expire and are copied easily. IAM roles for service accounts need an OIDC provider per cluster and a trust policy tied to its URL.

**Decision.** The agent receives temporary credentials from EKS Pod Identity. Terraform creates an IAM role whose trust policy accepts only the Pod Identity service with the session tags of this cluster, the `kube-triage` namespace, and the `kube-triage-agent` service account, and a Pod Identity association that binds the role to that service account. The role may invoke one model through one inference profile, and nothing else.

**Consequences.** No access key is stored in the cluster, and the credentials rotate automatically. The cluster needs the EKS Pod Identity Agent add-on but no OIDC provider. The role cannot subscribe the account to a model through AWS Marketplace, so an administrator makes the first call once. The local paths use the operator's own short-lived credentials from `aws configure sso` instead.

## A socat bridge instead of exposing Ollama on the network

**Context.** On Linux with Docker Engine, the pods of a kind cluster reach the host at the gateway address of the `kind` Docker network. Ollama listens only on `127.0.0.1` by default. Letting it listen on all addresses also exposes its API, which has no authentication, to every machine on the local network.

**Decision.** `make ollama-bridge` runs socat bound to the gateway address of the `kind` network and forwards it to Ollama on `127.0.0.1`. Only containers on that Docker network can reach the bridge. Docker Desktop needs no bridge, because it forwards `host.docker.internal` to the host.

**Consequences.** Ollama keeps its default configuration, and nothing new listens on the network interfaces of the machine. The bridge runs in a separate terminal and has to be started again after the cluster is recreated. Users who prefer a permanent setup can let Ollama listen on all addresses and protect port 11434 with a firewall, as [Path A](path-a-kind-ollama.md#how-the-agent-reaches-ollama) describes.
