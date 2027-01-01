# Security

This page describes the trust boundaries of the agent, the control at each boundary, and what each control does not cover. [SECURITY.md](../SECURITY.md) explains how to report a vulnerability.

![Security boundaries: untrusted alerts and cluster data enter the read-only agent pod, pass pattern-based redaction on the way to the selected model provider, and leave as a report that only a person can act on. A panel lists what the controls do not cover.](images/security-boundaries.png)

## Controls and their limits

| Control | What it does | What it does not cover |
| --- | --- | --- |
| Read-only ClusterRole | Grants the service account of the agent no write access and no access to Secrets | It spans all namespaces, so it does not separate tenants, and it does not apply to runs on your machine |
| Fixed set of read-only tools | The model cannot run a command or call another API | The model chooses names within the permitted reads |
| Redaction and evidence size limits | Remove known secret formats from tool results, reports, and the log, and limit the size of each result | Unusual formats, secrets that are cut off when a log is shortened, personal data, and host names |
| Limits on turns, calls, time, and size | End every investigation | They do not limit how many alerts a caller sends |
| Webhook token and NetworkPolicy | Restrict who can start an investigation | Both are disabled by default |
| Pod security settings | Run the container as a non-root user with a read-only root filesystem, without Linux capabilities or privilege escalation, and with the `RuntimeDefault` seccomp profile | The permissions of the service account and outbound network traffic |
| EKS Pod Identity role | Limits AWS access to one Bedrock model | The content that the agent sends to this model |
| Human review | No suggestion runs without a person | A misleading report can still lead to a wrong decision |

## Read-only access to Kubernetes

In a cluster, the agent uses its own service account. The ClusterRole of the Helm chart allows `get`, `list`, and `watch` on the resources that the evidence tools read and nothing else. It includes no Secrets, no exec, no port-forward, and no write. [deployment.md](deployment.md#rbac) lists every resource.

Two further checks support this:

- A [static test](../tests/test_read_only.py) fails on any call in the agent code that creates, changes, or deletes a resource, connects to a pod, or reads a Secret.
- `make rbac-check` asks the API server for the permissions of the service account. It works on the kind cluster of this repository. For other clusters, [Path C](path-c-eks-bedrock.md#verify) and [Path D](existing-cluster.md#verify) show equivalent `kubectl auth can-i` commands.

**On your machine, the ClusterRole does not apply.** `kube-triage investigate`, `kube-triage inspect`, and `make run` use your kubeconfig credentials, which often allow far more. Only the code keeps these runs read-only.

**The evaluation is an exception.** `kube-triage eval` creates and deletes namespaces, as [Evaluation and fault injection](#evaluation-and-fault-injection) describes.

## Namespace scope

The ClusterRole applies to every namespace, because an alert can come from any of them. The code narrows each investigation:

- **Namespaced tools** use the namespace in the alert. The model can choose the names of objects but not another namespace.
- **Node tools** read cluster-scoped objects. The model can name any node, and the events of a node come from every namespace.
- **Alerts without a namespace**, such as alerts about nodes, set no namespace limit for the namespaced tools.

The sender of an alert chooses its namespace. This scoping therefore keeps an investigation focused, but it is no isolation between tenants. Everyone who can call the webhook and read the reports can obtain log lines and object state from any namespace. On a cluster with several teams, protect the webhook and limit who can read the Slack channel and the log of the agent.

## Secrets

- The ClusterRole of the Helm chart grants no access to Secrets, and the code contains no call that reads them.
- The evidence lists environment variables by name and source, without the values in the specification. It can show the name of a Secret and its key.
- ConfigMaps are not readable unless `rbac.readConfigMaps` is enabled. No built-in tool reads them.
- The agent receives its own credentials as environment variables from the Secret that `existingSecret` names. The Helm values schema has no key for a credential, but it does not check the entries of `extraEnv`, so do not put a credential there.

These controls do not cover a secret outside a Secret object. An application can write one into its log or into an event, and some fields of a specification, such as the command of a probe, are collected as they were written. Redaction is the only control for these cases, and it has [limits](#redaction-and-its-limits).

## Redaction and its limits

Redaction applies pattern rules to the alert text and to tool results before they enter a prompt. The report with its error messages and the log lines of the agent are redacted as well. The rules cover private key blocks, JSON Web Tokens, `Authorization` headers, AWS access key IDs, GitHub and Slack tokens, Slack webhook URLs, API keys of model providers, passwords in URLs, and the values of keys such as `password` or `token`. [architecture.md](architecture.md#redaction-and-evidence-size-limits) lists them.

Redaction is a best-effort control. Values that can pass include:

- A secret without a recognisable format or key name, such as an AWS secret access key alone on a line or a password within a sentence.
- A password in a command-line flag without a separator, such as `-pPASSWORD`.
- A secret whose beginning was cut off. Container logs are shortened to their most recent lines before they are redacted, so the rest of a private key without its first line is not recognised.
- Email addresses, host names, IP addresses, user names, and business data. No rule covers them.

Prevent secrets in logs at their source. `Redactor.extend` in [redact.py](../src/kube_triage_agent/redact.py) adds rules for formats of your organisation. This needs a change in the code, because no setting adds rules.

## Untrusted input and prompt injection

Anyone who runs a workload can write log lines and events, and anyone who reaches the webhook can write labels and annotations. Such text can contain instructions for the model.

| Attempt | Result |
| --- | --- |
| Make the agent change the cluster | Not possible. No tool and no permission exist for it. |
| Make the agent run a command | Not possible. The agent starts no shell, and suggested commands are text. |
| Make the agent read more | Limited to the read-only tools and the limits of one investigation |
| Mislead the conclusion or the suggested commands | Possible. The system prompt tells the model to treat evidence as data, but a prompt is no security boundary. |

Review every suggested command before you run it, because its text can derive from untrusted input. The Slack notifier escapes control characters, so report text cannot mention users or channels.

## Webhook and network access

The webhook accepts requests without authentication by default. Inside the cluster, every pod that reaches the Service can then start an investigation, which uses model capacity and sends a report.

- **Token.** With `WEBHOOK_TOKEN`, the webhook requires a bearer token and compares it in constant time. [deployment.md](deployment.md#webhook-token) shows the setup for each path.
- **NetworkPolicy.** `networkPolicy.enabled=true` admits traffic only from the `monitoring` namespace. The cluster network must enforce NetworkPolicies. On Amazon EKS, the VPC CNI add-on does so only when its network policy support is enabled, and the Terraform configuration of Path C does not enable it.
- **Transport.** The agent serves plain HTTP. Use it only inside the cluster, or place an ingress with TLS in front of it.
- **Other endpoints.** `/healthz`, `/readyz`, and `/metrics` need no token. They expose counters but no alert content.
- **Volume.** The queue holds 100 alerts, and the number of workers is fixed. There is no rate limit and no limit for the size of a request.

Give the token only to Alertmanager. A sender with access can also reuse the fingerprint of a known alert, which marks the alert as a duplicate for the length of the cooldown.

## Model providers

The provider receives the prompts, which contain the alert and the evidence: pod names, log lines, events, images, and configuration names. Redaction reduces the exposure of secrets but does not rule it out, so choose a provider that may process this data.

| Provider | Destination of the evidence |
| --- | --- |
| Ollama | The endpoint in `LLM_BASE_URL`. The evidence stays on your machine or in your network when this endpoint does. The connection uses HTTP unless you configure HTTPS. |
| Amazon Bedrock | The AWS regions of the inference profile. A `us.` profile routes a request to one of several US regions, and a `global.` profile to regions worldwide. |
| Anthropic API | The API of Anthropic |
| OpenAI compatible endpoint | The operator of the endpoint in `LLM_BASE_URL` |

Slack is an additional recipient when its notifier is enabled, also with a local model. The agent itself stores nothing on disk, but the log collection of the cluster may keep its log with the reports.

## Delivery, queue, and recovery

The agent has no database. A failure can therefore lose an alert or a report:

| Event | Consequence |
| --- | --- |
| Slack rejects the message or does not answer within 10 seconds | The log shows `Notification failed`. The agent does not try again. With the console notifier, the report remains in the log. Without it, the report is lost. |
| The alert repeats after a failed delivery or a failed investigation | It is skipped as a duplicate until the cooldown ends |
| More than 100 alerts wait | Further alerts are dropped with the outcome `queue_full`. The webhook still answers `202`, so Alertmanager does not retry the delivery. It sends them again when their group changes or after its repeat interval. |
| The pod restarts | Queued alerts, running investigations, and the deduplication state are lost. Alertmanager sends alerts that still fire again after its repeat interval. |
| A rolling update replaces the pod | Two pods can run for a short time, each with its own state |

Monitor `kube_triage_alerts_received_total{outcome="queue_full"}`, `kube_triage_investigations_total{result="failed"}`, and the log message `Notification failed`. No metric counts failed notifications.

## Kubernetes context isolation

| Command | Cluster that it uses |
| --- | --- |
| Make targets for the kind cluster | Always the context `kind-kube-triage`, except that a `--context` in the `ARGS` of `make eval` overrides it |
| `make aws-up`, `make aws-down` | Always the context `kube-triage-aws`. `make aws-up` also makes it the current context of your kubeconfig. |
| `kube-triage investigate` and `kube-triage inspect` | `--context`, then `KUBE_TRIAGE_KUBE_CONTEXT`, then the current context |
| `make run`, `kube-triage serve` | `KUBE_TRIAGE_KUBE_CONTEXT`, then the current context |
| `kube-triage eval` | `--context`, then `KUBE_TRIAGE_KUBE_CONTEXT`, then the current context |
| The kubectl and Helm commands of Path D | The current context |

Check the current context with `kubectl config current-context` before you use a command that depends on it. `kube-triage eval` changes the cluster, does not check that it is a test cluster, and does not ask for confirmation, so always pass `--context` to it.

## AWS account, region, and ownership

- **Account.** `make aws-up` and `make aws-down` print the account and the identity of the active credentials. They do not compare them with an expected account, so read this line before you approve a plan.
- **Region.** The region comes from the Terraform variable `region`. The model must be available there through an inference profile with the matching prefix.
- **Ownership.** Terraform manages the resources in its state and adds the tag `Project=kube-triage-agent` to every resource that supports tags. It does not adopt or delete other resources of the account.
- **API endpoint.** `allowed_cidrs` limits the public endpoint of the cluster. The value `0.0.0.0/0` is rejected, but other wide ranges are not. Use a single address with `/32`.
- **Role of the agent.** The role accepts only the `kube-triage-agent` service account in the `kube-triage` namespace of this cluster. It may invoke one model through one inference profile.

Use a sandbox account, because the identity that runs Terraform needs broad permissions.

## Evaluation and fault injection

`kube-triage eval` runs kubectl with your credentials, in any context that [Kubernetes context isolation](#kubernetes-context-isolation) describes. Use it only on a test cluster.

- The harness works in namespaces that it creates with the label `app.kubernetes.io/managed-by=kube-triage-eval`. It leaves an existing namespace without this label unchanged and records an error.
- It accepts four kinds of Chaos Mesh experiments and refuses selectors that name other namespaces, pods, or clusters.
- Chaos Mesh runs a privileged daemon on every worker node. The provided values restrict it to namespaces with the annotation `chaos-mesh.org/inject=enabled`, and `make chaos-install` stops when a protected namespace carries this annotation.
- `make chaos-install` works only on the kind cluster of this repository.

[evaluation.md](evaluation.md#safety-limits) describes every limit.

## Cleanup and Terraform state

`make aws-down` removes the environment of Path C. It has these limits:

- **The only confirmation comes late.** The target uninstalls every Helm release in the cluster of the context `kube-triage-aws` and deletes the `demo` namespace before Terraform shows its plan and asks for `yes`. Do not install other applications in this cluster.
- **The account is not checked.** The target prints the AWS account of the active credentials but does not compare it with the account of the deployment.
- **A failed removal stops the target.** When a Helm release or the `demo` namespace cannot be removed, Terraform does not run, and the billable AWS resources remain until you fix the cause and run the target again.

[Teardown](path-c-eks-bedrock.md#teardown) lists what to check before you run it.

The Terraform state records every resource, including the account ID and the settings of the cluster:

- Keep the local state file until the cleanup has finished. Terraform cannot find the resources without it.
- Do not commit the state, a saved plan, or `terraform.tfvars`. The repository ignores the files `*.tfstate`, `*.tfplan`, and `*.tfvars`.
- For a shared state, use a private, versioned, and encrypted S3 bucket, as [deployment.md](deployment.md#terraform-state-in-amazon-s3) shows. The file `backend.tf` then contains the name of the bucket, so keep it out of a public repository.

## Recommended settings for a shared cluster

1. Set `WEBHOOK_TOKEN` and enable the NetworkPolicy on a network that enforces it.
2. Limit the namespaces of the alert rules with `prometheusRule.namespaceMatcher` and of the route with `alertmanagerConfig.matchers`.
3. Keep `console` in `NOTIFIERS`, and restrict access to the log of the agent.
4. Send reports to a private Slack channel with a limited number of members.
5. Select a provider and a region that may process log content.
6. Leave `rbac.readConfigMaps` disabled.
7. Alert on failed investigations and on alerts that the queue drops.
