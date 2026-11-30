# Configuration

kube-triage-agent reads all configuration from environment variables: agent and server settings use the prefix `KUBE_TRIAGE_`, LLM settings use the prefix `LLM_`, and the webhook token and the notifiers use the names `WEBHOOK_TOKEN`, `NOTIFIERS`, and `SLACK_WEBHOOK_URL`. It also reads a `.env` file in the current directory, and values from the environment take precedence over the file. [.env.example](../.env.example) lists every variable with its default.

```sh
cp .env.example .env
```

In Kubernetes, the Helm chart sets these variables from its values and from an existing Secret, as [deployment.md](deployment.md) describes.

## Agent variables

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_KUBE_CONFIG_MODE` | `auto` | How to load Kubernetes credentials: `auto`, `in_cluster`, or `kubeconfig`. `auto` uses the pod service account when the `KUBERNETES_SERVICE_HOST` variable is set and kubeconfig otherwise. |
| `KUBE_TRIAGE_KUBE_CONTEXT` | current context | Kubeconfig context to use. The kubeconfig file is found through the standard `KUBECONFIG` variable or `~/.kube/config`. |
| `KUBE_TRIAGE_K8S_TIMEOUT_SECONDS` | `10` | Timeout for each Kubernetes API request. A failed connection is retried once, but a request that times out waiting for a response is not retried. |
| `KUBE_TRIAGE_PROMETHEUS_URL` | unset | Base URL of the Prometheus HTTP API, such as `http://localhost:9090`. When unset, the agent skips the Prometheus metrics. |
| `KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS` | `10` | Timeout for each Prometheus query. |
| `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS` | `8000` | Maximum size in characters of each tool output. Longer output is truncated with a marker that states how many characters were removed. The minimum is 500. |
| `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` | `5` | Maximum number of model turns in the investigation loop, from 1 to 20. |
| `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` | `300` | Time budget of the investigation loop. The report is written after the loop ends. |

## Server variables

These variables configure `kube-triage serve`, described in [server.md](server.md).

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_SERVER_HOST` | `127.0.0.1` | Address that the server listens on. Use `0.0.0.0` in a container. |
| `KUBE_TRIAGE_SERVER_PORT` | `8080` | Port that the server listens on. |
| `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES` | `30` | An alert with the same fingerprint as an alert queued within this time is skipped. `0` turns deduplication off. |
| `KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS` | `2` | Maximum number of investigations that run at the same time, from 1 to 32. |
| `WEBHOOK_TOKEN` | unset | When set, the webhook requires the header `Authorization: Bearer <token>`. |
| `NOTIFIERS` | `console` | Comma separated list of notifiers: `console` and `slack`. |
| `SLACK_WEBHOOK_URL` | unset | URL of the Slack incoming webhook. Required when `NOTIFIERS` includes `slack`. Treat it as a secret. |

## LLM variables

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `ollama` | `ollama`, `bedrock`, `anthropic`, `openai`, or `fake`. See [llm-providers.md](llm-providers.md) for each provider. |
| `LLM_MODEL` | provider default | `qwen3:8b` for ollama, `claude-opus-5-5` for anthropic, and the inference profile `us.anthropic.claude-haiku-4-5-20251001-v1:0` for bedrock. Required for openai. Use `qwen3:4b-instruct` with ollama on slower machines. |
| `LLM_BASE_URL` | provider default | Base URL of the model API. Ollama defaults to `http://localhost:11434`. Set it to the endpoint of any OpenAI compatible server. |
| `LLM_REGION` | AWS configuration | AWS region for bedrock. The prefix of the inference profile in `LLM_MODEL` must match it, such as `us.` for `us-east-1`, as [llm-providers.md](llm-providers.md#bedrock-inference-profiles) explains. |
| `LLM_TEMPERATURE` | model default | Sampling temperature from 0 to 2. Current Claude models reject sampling parameters, so leave it unset for anthropic and bedrock. |
| `LLM_THINKING` | `false` | Thinking mode of the model, for ollama. It is off by default to keep CPU-only machines fast. Hybrid models such as `qwen3:8b` then answer without reasoning. Thinking-only models such as `qwen3:4b` reason in any case, which makes them slower. |
| `LLM_TIMEOUT_SECONDS` | `300` | Timeout of each model request. |
| `LLM_MAX_TOKENS` | provider default | Maximum output tokens per request: 4096 for ollama and openai, 16000 for anthropic and bedrock. |
| `LLM_CONTEXT_WINDOW` | `8192` | Context window in tokens that Ollama allocates for the model. The agent keeps the investigation small enough to fit, so a larger window uses more memory and allows longer investigations. |
| `LLM_API_KEY` | unset | API key for anthropic and openai. When unset, the standard `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` variable is used. Bedrock uses the standard AWS credentials. |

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
