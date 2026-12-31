# Configuration reference

The agent reads every setting from environment variables and from a `.env` file in the current directory. The environment takes precedence. [.env.example](../.env.example) lists every variable with its default.

In Kubernetes, the Helm chart sets these variables from its values and from an existing Secret, as [deployment.md](deployment.md#helm-chart) describes. An invalid value stops the agent with an error that names the variable.

- [Agent variables](#agent-variables)
- [Variables of the libraries](#variables-of-the-libraries)
- [Make variables](#make-variables)
- [Change a setting on each path](#change-a-setting-on-each-path)

## Agent variables

### Cluster and metrics

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_KUBE_CONFIG_MODE` | `auto` | How to load Kubernetes credentials: `auto`, `in_cluster`, or `kubeconfig`. `auto` uses the service account of the pod when `KUBERNETES_SERVICE_HOST` is set, and kubeconfig otherwise. |
| `KUBE_TRIAGE_KUBE_CONTEXT` | current context | Kubeconfig context to use. The kubeconfig file is found through `KUBECONFIG` or `~/.kube/config`. |
| `KUBE_TRIAGE_K8S_TIMEOUT_SECONDS` | `10` | Timeout of each Kubernetes API request, up to 300. A failed connection is retried once. |
| `KUBE_TRIAGE_PROMETHEUS_URL` | empty | Base URL of the Prometheus HTTP API, such as `http://localhost:9090`. Empty skips the Prometheus metrics. |
| `KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS` | `10` | Timeout of each Prometheus query, up to 300 |

### Investigation limits

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS` | `8000` | Maximum size in characters of each tool output, after redaction. The minimum is 500. |
| `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` | `5` | Maximum number of model turns in the investigation loop, from 1 to 20 |
| `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` | `900` for ollama, `300` otherwise | Time budget of the investigation loop, up to 3600. The report is written after the loop ends, within `LLM_TIMEOUT_SECONDS` for each attempt. |

### Webhook server

| Variable | Default | Description |
| --- | --- | --- |
| `KUBE_TRIAGE_SERVER_HOST` | `127.0.0.1` | Address of the webhook server. The container uses `0.0.0.0`. |
| `KUBE_TRIAGE_SERVER_PORT` | `8080` | Port of the webhook server |
| `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES` | `30` | Minutes during which an alert with the same fingerprint is not investigated again. `0` turns deduplication off. |
| `KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS` | `2` | Maximum number of investigations at the same time, from 1 to 32 |
| `WEBHOOK_TOKEN` | empty | When set, the webhook requires `Authorization: Bearer <token>`. Keep it in a Secret. |

### Notifications

| Variable | Default | Description |
| --- | --- | --- |
| `NOTIFIERS` | `console` | Comma separated list of notifiers: `console` and `slack` |
| `SLACK_WEBHOOK_URL` | empty | URL of the Slack incoming webhook, required by the `slack` notifier. Keep it in a Secret. |

### Language model

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `ollama` | `ollama`, `bedrock`, `anthropic`, `openai`, or `fake` |
| `LLM_MODEL` | provider default | `qwen3:8b` for ollama, `us.anthropic.claude-haiku-4-5-20251001-v1:0` for bedrock, and `claude-opus-5-5` for anthropic. Required for openai. |
| `LLM_BASE_URL` | provider default | Base URL of the model API. Ollama defaults to `http://localhost:11434`. Set it for any OpenAI compatible endpoint. |
| `LLM_REGION` | AWS configuration | AWS region for bedrock. It must match the prefix of the inference profile, such as `us-east-1` for `us.`. |
| `LLM_TEMPERATURE` | model default | Sampling temperature from 0 to 2. Leave it empty for anthropic and bedrock, because current Claude models reject it. |
| `LLM_THINKING` | `false` | Thinking mode of Ollama models. It slows every answer, so keep it off on a CPU-only machine. |
| `LLM_TIMEOUT_SECONDS` | `900` for ollama, `300` otherwise | Timeout of each model request. The agent stops waiting when a request reaches it. |
| `LLM_MAX_TOKENS` | provider default | Maximum output tokens per request: 4096 for ollama and openai, 16000 for anthropic and bedrock |
| `LLM_CONTEXT_WINDOW` | `8192` | Context window in tokens that Ollama allocates, at least 4096. The investigation is kept small enough to fit. |
| `LLM_API_KEY` | empty | API key for anthropic and openai. Empty uses `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. |

[llm-providers.md](llm-providers.md) explains the providers and the models.

## Variables of the libraries

The agent also honours the standard variables of its libraries: `KUBECONFIG` for the kubeconfig file, `AWS_PROFILE` and the other AWS variables for the bedrock provider, and `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`.

## Make variables

The make targets read these variables. `make` without a target lists every target with a short description.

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
| `ARGS` | `make eval` | none | Options of `kube-triage eval`, such as `--model fake --scenario crashloop`, as [evaluation.md](evaluation.md#run-the-evaluation) lists |

## Change a setting on each path

The variables reach the agent in a different way on each path. Each Helm value under `config` and `llm` in [values.yaml](../deploy/helm/kube-triage-agent/values.yaml) corresponds to one variable. The examples change `config.dedupCooldownMinutes`, which sets `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES`.

### Path A

`make deploy` passes `LLM_PROVIDER`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` to the agent, for example `LLM_MODEL=qwen3:8b make deploy`. Set any other value with Helm. `make deploy` resets such a value, so run the command again after it:

```sh
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent --kube-context kind-kube-triage \
  --namespace kube-triage --reuse-values --set config.dedupCooldownMinutes=60 --wait
```

### Path B

Add the variable to `.env` in the root of the repository, or export it, before `make run` or `kube-triage investigate`:

```sh
echo 'KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES=60' >> .env
```

### Path C

Use the `helm upgrade` command of Path A with `--kube-context kube-triage-aws`, and run it again after `make aws-up`, which resets it.

Change the model and the region in `terraform.tfvars` instead, because the IAM policy of the agent must name the same model. [Path C: switch models](llm-providers.md#path-c-switch-models) shows how.

### Path D

Set the value in `my-values.yaml` and run the install command of [Path D](existing-cluster.md#install) again.
