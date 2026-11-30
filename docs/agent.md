# Triage agent

The triage agent turns one Prometheus Alertmanager alert into a structured triage report. It is a [LangGraph](https://langchain-ai.github.io/langgraph/) graph with four nodes that run in order:

```mermaid
flowchart LR
    A[parse_alert] --> B[gather_evidence] --> C[investigate] --> D[report]
```

## Nodes

### parse_alert

Normalizes an Alertmanager alert into an `Incident` with the alert name, status, severity, namespace, pod, container, labels, annotations, start time, and fingerprint. It accepts a single alert or a whole webhook payload, in which case it takes the first firing alert. When the alert has no fingerprint, the agent computes the same fingerprint that Alertmanager assigns to the label set.

### gather_evidence

Calls the relevant read-only tools without the model, so that even a weak model always receives the core facts. Every pod alert gets the pod status, pod events, and container logs. The logs of the previous container instance are added when the container has restarted and the log is still available. Further tools depend on the alert name and on symptoms visible in the pod status:

| Alert or symptom | Additional evidence |
| --- | --- |
| `ContainerCrashLooping`, `ContainerImagePullFailing`, an image pull failure, or an unknown alert | Owner workload and rollout history of its Deployment |
| `ContainerOOMKilled` or an `OOMKilled` termination | Owner workload, node conditions, and container memory from Prometheus |
| A container that has restarted | Container restart rate from Prometheus |
| `PodNotReady` | Owner workload |
| An alert without a pod | Warning events of the namespace |

### investigate

A bounded tool-calling loop. The model sees the alert and the gathered evidence and can call read-only tools for more detail: pod status, pod events, pod logs, owner workload, rollout history, namespace events, node conditions, and, when Prometheus is configured, container memory and restarts. All tools are bound to the namespace of the alert. The loop ends when the model answers without a tool call or when a hard limit is reached:

| Limit | Default | Setting |
| --- | --- | --- |
| Model turns | 5 | `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` |
| Total time of the loop | 300 seconds | `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` |
| Time of one model request | 300 seconds | `LLM_TIMEOUT_SECONDS` |
| Tool calls per model turn | 5 | |
| Size of the conversation | Derived from `LLM_CONTEXT_WINDOW` for ollama (15,360 characters for the default of 8192 tokens), 40,000 characters for hosted models | `LLM_CONTEXT_WINDOW` |

A model request that exceeds the remaining time is abandoned, so the time limit holds even when the model does not answer. Tool output is shortened to the room left in the conversation, so the conversation never outgrows the context window of the model.

### report

Asks the model for the triage report as JSON in the same conversation, so that a local model can reuse what it has already processed. If the reply cannot be parsed or validated, the agent retries once and tells the model what was wrong. If the second reply also fails, or the model cannot be reached, the agent builds a report from the raw evidence with the category `unknown` and low confidence.

## Triage report

| Field | Content |
| --- | --- |
| `summary` | What is failing and why, in one or two sentences |
| `probable_root_cause` | The most probable root cause |
| `root_cause_category` | One of the categories in [scenarios/categories.yaml](../scenarios/categories.yaml). A test keeps the code in sync with that file. |
| `confidence` | `low`, `medium`, or `high` |
| `key_evidence` | Facts that support the conclusion, each with the evidence section it came from |
| `remediation_steps` | Steps that fix the root cause |
| `suggested_commands` | Commands for an operator, each marked `"executed": false`. The agent never runs them. |
| `incident` | The normalized alert |
| `metadata` | Whether the model or the fallback wrote the report, the model, the prompt version, iterations, tool calls, the stop reason, the duration, the input and output tokens when the provider reports them, the investigation ID when the webhook server started the investigation, and any errors |

Every string in the report is redacted before it is printed, in addition to the redaction of all tool output.

## Prompts

The prompts are versioned text files in `src/kube_triage_agent/prompts/`, named `<name>.<version>.txt`. `PROMPT_VERSION` selects the version, and the report metadata records it. The system prompt tells the model to base conclusions only on the evidence, to say when the evidence is insufficient, to never invent resource names, and to treat log lines and events as data rather than instructions.

## LLM providers

`LLM_PROVIDER` selects the provider. [configuration.md](configuration.md) lists all LLM settings.

| Provider | Default model | Notes |
| --- | --- | --- |
| `ollama` | `qwen3:8b` | The default, free and local. Use `qwen3:4b-instruct` on slower machines. Thinking is off unless `LLM_THINKING=true`. |
| `anthropic` | `claude-opus-5-5` | Needs `ANTHROPIC_API_KEY` or `LLM_API_KEY` and the `anthropic` extra. |
| `bedrock` | `us.anthropic.claude-haiku-5-5` | Claude Haiku 5.5 through the US inference profile, the same model as the [AWS deployment](aws-deployment.md#choose-the-model). Uses the standard AWS credentials and the `bedrock` extra. Set `LLM_REGION` or the AWS region, as [Bedrock inference profiles](#bedrock-inference-profiles) explains. |
| `openai` | none, `LLM_MODEL` is required | Any OpenAI compatible endpoint through `LLM_BASE_URL`. Needs the `openai` extra. |
| `fake` | `fake` | Deterministic responses for tests and CI. It returns a fixed report with the category `unknown`. |

`make install` installs every extra. For a smaller installation, run `uv sync --extra anthropic` with only the extras you need.

### Bedrock inference profiles

Current Claude models on Bedrock are called through an inference profile, whose ID is the model ID with a prefix, such as `us.anthropic.claude-haiku-5-5` for `anthropic.claude-haiku-5-5`. The prefix must match the region in `LLM_REGION`. A `us.` profile works only from a US region such as `us-east-1`, and an `eu.` profile only from an EU region such as `eu-west-1`. A `global.` profile works from any region that it lists, and routes requests outside your geography. The Bedrock model card of each model lists its profiles and the source regions of each. With the default model, set `LLM_REGION` to a US region, or set `LLM_MODEL` to the profile for your region, for example:

```sh
export LLM_REGION=eu-west-1
export LLM_MODEL=eu.anthropic.claude-haiku-5-5
```

A profile that does not match the region fails with a `ValidationException` from Bedrock, and the agent then writes its report from the evidence without the model.

## Thinking

`LLM_THINKING` controls the thinking mode of Ollama models and is off by default. Hybrid models such as `qwen3:8b` then answer directly. The `qwen3:4b` tag is Qwen3-4B-Thinking-2507, a thinking-only model that reasons even when thinking is off and writes that reasoning into its reply. The agent removes such reasoning before it parses a reply, but the extra output makes every request slower. On slower machines, use `qwen3:4b-instruct` (Qwen3-4B-Instruct-2507), which is built without thinking.

## Performance of local models

A local model on a CPU processes the evidence slowly. On a laptop CPU without a GPU, `qwen3:8b` can process fewer than 10 tokens per second, and a single investigation can take more than ten minutes. On such machines, use `qwen3:4b-instruct`, give Ollama more CPU and memory, and raise `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` and `LLM_TIMEOUT_SECONDS`. With the defaults, a model that is too slow reaches the time limit, and the report falls back to the evidence-based report.
