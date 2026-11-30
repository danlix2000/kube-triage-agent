# Configuration

kube-triage-agent reads all configuration from environment variables with the prefix `KUBE_TRIAGE_`. It also reads a `.env` file in the current directory, and values from the environment take precedence over the file. [.env.example](../.env.example) lists every variable with its default.

```sh
cp .env.example .env
```

## Variables

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_KUBE_CONFIG_MODE` | `auto` | How to load Kubernetes credentials: `auto`, `in_cluster`, or `kubeconfig`. `auto` uses the pod service account when the `KUBERNETES_SERVICE_HOST` variable is set and kubeconfig otherwise. |
| `KUBE_TRIAGE_KUBE_CONTEXT` | current context | Kubeconfig context to use. The kubeconfig file is found through the standard `KUBECONFIG` variable or `~/.kube/config`. |
| `KUBE_TRIAGE_K8S_TIMEOUT_SECONDS` | `10` | Timeout for each Kubernetes API request. A failed connection is retried once, but a request that times out waiting for a response is not retried. |
| `KUBE_TRIAGE_PROMETHEUS_URL` | unset | Base URL of the Prometheus HTTP API, such as `http://localhost:9090`. When unset, the agent skips the Prometheus metrics. |
| `KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS` | `10` | Timeout for each Prometheus query. |
| `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS` | `8000` | Maximum size in characters of each tool output. Longer output is truncated with a marker that states how many characters were removed. The minimum is 500. |

Invalid values, such as a Prometheus URL without `http://` or `https://`, stop the agent with an error that names the variable.

## Evidence tools

The agent gathers evidence with read-only tools. Each tool applies a timeout and returns either a compact result or an error result, such as `not_found` when a pod has already been deleted. A tool never raises an exception into the agent.

| Tool | Returns |
| --- | --- |
| Pod status | Phase, conditions, container states, restart counts, last termination reason and exit code, and a summary of each container spec |
| Pod events | The most recent events about the pod, oldest first |
| Pod logs | The last lines of a container log, optionally of the previous container instance |
| Owner workload | The ReplicaSet and Deployment, StatefulSet, or DaemonSet that manages the pod |
| Rollout history | Recent ReplicaSets of a Deployment with revision, images, creation time, and change cause |
| Namespace events | Events in the namespace within a time window |
| Node conditions | Conditions, pressure flags, and taints of the node that runs the pod |
| Container memory | Current and peak working set memory of each container compared to its limit, from Prometheus |
| Container restarts | Total restarts and the restart rate of each container, from Prometheus |

The container spec summary lists environment variables by name and source only. Their values are never collected. The agent never reads Secrets and never creates, updates, patches, or deletes resources.

## Redaction and output limits

Before any tool output can reach an LLM, the agent redacts sensitive values and then truncates the output to `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS`. Redaction replaces these values with `[REDACTED]`:

- Private key blocks
- JSON Web Tokens, including Kubernetes service account tokens
- Authorization headers and bearer tokens
- AWS access key IDs, GitHub tokens, Slack tokens and webhook URLs, and LLM provider API keys
- Passwords in URLs and connection strings, such as `postgres://user:password@host`
- Values of keys that name a secret, such as `password`, `token`, `api_key`, or `client_secret`, in key=value, YAML, and JSON form

Logs are truncated to keep the most recent lines. Redaction rules are defined in `src/kube_triage_agent/redact.py` and can be extended with `Redactor.extend`.
