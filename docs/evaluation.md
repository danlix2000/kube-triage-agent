# Evaluation

`kube-triage eval` measures how well each model diagnoses the [failure scenarios](../scenarios/README.md). For each scenario, it applies the manifest in a namespace of its own, waits until the failure is visible, runs the investigation the same way `kube-triage investigate` does, scores the report against the expected result of the scenario, and deletes the namespace again. One run can compare several models and repeat each investigation to measure consistency.

## What is measured

Each investigation of one scenario with one model is a run. For every run, the evaluation records:

| Measure | Meaning |
| --- | --- |
| Category | Whether the reported `root_cause_category` is one of the `acceptable_categories` in `expected.yaml` |
| Root cause | Whether the probable root cause and the summary of the report mention every one of the `key_facts` in `expected.yaml` |
| Fallback | Whether the agent fell back to the report that it builds from the evidence without the model, and why |
| Duration | The seconds from the start of the investigation to the finished report |
| Tokens | The input and output tokens of every model request, when the provider reports them |
| Iterations, tool calls, stop reason | How the investigation loop ran and why it stopped, as in the metadata of the report |
| Cost | The cost of the tokens, only when you provide a [prices file](#cost) |

The summary then shows for each model the category accuracy, the root cause accuracy, the fallback rate, the median and 90th percentile duration, the median tokens per investigation, and the cost when prices are known.

## How a run works

1. **Prepare.** The namespace of a scenario is `eval-<scenario>`, such as `eval-crashloop`. If it exists from an interrupted evaluation, it is deleted first. A namespace of that name that the evaluation did not create is left as it is, and the runs of the scenario are recorded as errors.
2. **Apply.** The evaluation creates the namespace with the label `app.kubernetes.io/managed-by=kube-triage-eval` and applies `manifest.yaml` with every object moved into it.
3. **Wait.** It polls the cluster every 5 seconds, for up to 300 seconds by default, until the failure that the alert of the scenario reports is visible. The table below lists what it waits for.
4. **Investigate.** It builds the alert of the scenario for the object that fails, as `kube-triage investigate` does with `--alert-name` and `--label`, and runs the agent graph with each model in turn, all runs of one model after another. Every model investigates the same running scenario.
5. **Delete.** It deletes the namespace and waits until it is gone, also when a step fails or the evaluation is interrupted with Ctrl+C.

| Alert of the scenario | The evaluation waits until |
| --- | --- |
| `ContainerCrashLooping` | A container of the workload has restarted |
| `ContainerOOMKilled` | A container of the workload was terminated with the reason `OOMKilled` |
| `ContainerImagePullFailing` | A container of the workload waits with a reason such as `ErrImagePull` or `ImagePullBackOff` |
| `PodNotReady` | A running pod of the workload is not ready and has a warning event, such as a failed probe |
| `JobFailed` | The Job has the `Failed` condition |
| `PersistentVolumeClaimPending` | The claim is `Pending` and has a warning event |
| `HorizontalPodAutoscalerMaxedOut` | The autoscaler runs at its maximum replicas |
| `ServiceWithoutReadyEndpoints` | The Service has no ready endpoints while a pod of the workload runs |

The agent stays read-only during the evaluation. Only the harness changes the cluster: it runs `kubectl apply` and `kubectl delete namespace` with your kubeconfig credentials, and it deletes only namespaces that carry its label. A test in `make test` fails if any other module imports `subprocess`, which runs external commands such as kubectl. Run the evaluation on a test cluster, such as the kind cluster of this repository, never on a cluster that serves real workloads.

## Scoring

- **Category.** Correct when the reported category is in `acceptable_categories`. `unknown` is never acceptable.
- **Root cause.** Correct when the probable root cause and the summary together contain every key fact, compared without regard to case. The namespace of the scenario and the alert name are removed from the text first, because the evaluation supplies them: otherwise the namespace `eval-hpa-maxed` or the alert `HorizontalPodAutoscalerMaxedOut` would match the key fact `max` without any analysis. `missing_facts` lists the facts that a report did not mention.
- **Fallback.** A report that the agent built from the evidence, because the model did not return a valid report, counts as wrong for both the category and the root cause, whatever it contains. `fallback_reason` records why, such as `the model reply could not be parsed twice` or `the model call failed: ConnectError`.
- **Errors.** A run that could not be scored is recorded with the status `error`: the scenario could not be applied, its failure did not become visible in time, or the investigation raised an error. Errors are counted on their own and left out of the accuracy, because they say nothing about the model.

`kube-triage eval` exits with code 1 when any run is an error or a namespace could not be deleted, and with code 0 otherwise, whatever the accuracy.

### Limits of the scoring

- **Key facts are text matches.** A report can name every key fact and still draw the wrong conclusion, and a correct report that paraphrases a fact, such as `24 MiB` for `24Mi`, fails. Read `probable_root_cause` in `runs.jsonl` before you trust a difference between models.
- **Short facts match inside longer words.** The fact `max` also matches `maximum` and `maxed`.
- **Few scenarios.** With 11 scenarios, one scenario changes the accuracy by about 9 percentage points. Use `--runs 3` or more, and compare models on the same scenarios.
- **Simple failures.** Each scenario has one cause in an otherwise quiet namespace. Real incidents have noise and several symptoms, so the accuracy here is an upper bound.
- **The scenario keeps running.** Restart counts and back-off delays grow while the models investigate, so later runs see slightly different evidence than earlier runs.
- **Timing depends on the machine.** Durations include the time that the cluster takes to answer the tools. For Ollama, the first run of a model after another model includes the time to load it, which the 90th percentile shows.
- **Manual alerts.** The evaluation builds each alert itself, as `kube-triage investigate` does, so the alert carries the summary of a manual investigation instead of the annotations of the alert rule, and no severity.

## Run the evaluation

The evaluation needs the kind cluster from `make cluster`. It does not need the monitoring stack or the agent in the cluster. `hpa-maxed` needs metrics-server, which `make metrics-server` installs. Install every optional provider package with `make install`.

`make eval` runs `kube-triage eval` on the kind cluster and passes `ARGS` to it:

```sh
make eval ARGS="--model fake --scenario crashloop --scenario job-failure"
```

To evaluate on another test cluster, run the command itself with its context:

```sh
uv run kube-triage eval --context YOUR_TEST_CONTEXT --model fake
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--scenario`, `-s` | Every scenario | A scenario to evaluate. Repeat it for several scenarios. |
| `--model`, `-m` | The model of `LLM_PROVIDER` and `LLM_MODEL` | A model as `provider:model`, such as `ollama:qwen3:8b`, or a provider alone for its default model. Repeat it to compare models. |
| `--runs` | `1` | Investigations of each scenario with each model |
| `--output` | `eval-results/<start time>` | The directory for `runs.jsonl` and `summary.md`. It must not hold results already. Git ignores `eval-results/`. |
| `--prices` | `eval-prices.yaml` when it exists | The [prices file](#cost) |
| `--wait-timeout` | `300` | Seconds to wait until the failure of a scenario is visible |
| `--scenarios-dir` | `scenarios` | The directory with the scenario folders |
| `--context` | `KUBE_TRIAGE_KUBE_CONTEXT`, or the current context | The kubeconfig context. `make eval` sets `kind-kube-triage`. |
| `--prometheus-url` | `KUBE_TRIAGE_PROMETHEUS_URL` | Prometheus for the metrics evidence. Without it, the agent investigates without metrics. |
| `--verbose`, `-v` | Off | Log the progress of the agent |

The `LLM_` variables other than the provider and the model, such as `LLM_BASE_URL`, `LLM_REGION`, and `LLM_TIMEOUT_SECONDS`, apply to every model of a run. Leave `LLM_BASE_URL` empty when you compare Ollama with a hosted provider. The agent reads them from the environment and from `.env`, as [Configuration](../README.md#configuration) describes.

### Fake provider

The `fake` provider needs no model and returns a fixed report with the category `unknown`, so every run scores as wrong. Use it to check that a scenario and the harness work:

```sh
make eval ARGS="--model fake"
```

### Ollama

The evaluation runs on your machine, so it reaches Ollama at `http://localhost:11434` without `make ollama-bridge`:

```sh
ollama pull qwen3:4b-instruct
make eval ARGS="--model ollama:qwen3:4b-instruct --runs 3"
```

On a CPU without a GPU, each investigation takes minutes, so start with a few scenarios.

### Anthropic API

```sh
export ANTHROPIC_API_KEY=YOUR_ANTHROPIC_API_KEY
make eval ARGS="--model anthropic:claude-opus-5-5 --runs 3"
```

### Amazon Bedrock

Use the AWS profile and the region of [Path B](path-b-kind-bedrock.md#configure-the-agent):

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
export LLM_REGION=us-east-1
make eval ARGS="--model bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 --runs 3"
```

### OpenAI compatible endpoints

```sh
export LLM_BASE_URL=https://api.openai.com/v1
export OPENAI_API_KEY=YOUR_API_KEY
make eval ARGS="--model openai:YOUR_MODEL_NAME --runs 3"
```

### Compare models

Repeat `--model` to evaluate several models on the same running scenarios:

```sh
make eval ARGS="--model ollama:qwen3:4b-instruct --model bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 --runs 3"
```

If the agent also runs in the cluster, as in Path A, the alert rules can fire for the `eval-` namespaces while a scenario runs, and that agent investigates them too. Run `make undeploy` first to avoid those investigations.

### Cost

The repository ships no prices, because they differ by provider, region, and contract, and they change. To see the cost of each investigation, create `eval-prices.yaml` in the repository, which git ignores, or pass another file with `--prices`. It lists the price per million input tokens and per million output tokens of each model, named as `provider:model` exactly as the results name it. The values below show the format only and are not real prices. Take the prices from the price page of each provider:

```yaml
currency: USD
models:
  "anthropic:claude-opus-5-5":
    input_per_million_tokens: 1.0
    output_per_million_tokens: 2.0
  "ollama:qwen3:4b-instruct":
    input_per_million_tokens: 0
    output_per_million_tokens: 0
```

`currency` is only a label for the summary and defaults to `USD`. A model without an entry, or a provider that reports no tokens, shows `n/a` as its cost. The cost is the token count times the price, without discounts such as prompt caching. Without a prices file, the summary shows tokens only.

## Add a scenario

1. Create the scenario folder as [scenarios/README.md](../scenarios/README.md#add-a-scenario) describes. `make test` checks its files.
2. Use an alert from the table in [How a run works](#how-a-run-works). For an alert about a pod, the pods of the workload must have names that start with `workload`, and `alert_labels` is `{}`. For any other alert, `alert_labels` names the object, as the alert rule does, such as `{job_name: invoice-export}`.
3. Give every object in `manifest.yaml` a `metadata.namespace`, which the evaluation replaces. Objects without a namespace, such as a StorageClass, are not supported, because deleting the namespace must remove everything that the scenario created. Refer to other objects by their short names, and read the namespace at run time when a workload needs it, as `permission-denied` reads it from its ServiceAccount token mount.
4. Choose key facts that only a correct diagnosis names, such as the missing variable or the object at fault. The namespace and the alert name never count.
5. Check that the failure becomes visible and the harness works, then evaluate a model:

```sh
make eval ARGS="--model fake --scenario YOUR_SCENARIO"
make eval ARGS="--model ollama:qwen3:4b-instruct --scenario YOUR_SCENARIO --runs 3"
```

## Read the results

Each evaluation writes two files to its output directory:

| File | Content |
| --- | --- |
| `runs.jsonl` | One JSON object per run, written as soon as the run ends, so an interrupted evaluation keeps the finished runs |
| `summary.md` | The summary per model and per scenario as Markdown, to copy into documentation |

The terminal shows the same summary as two tables. The columns per model:

| Column | Meaning |
| --- | --- |
| `Runs` | The runs of the model, scored or not |
| `Category`, `Root cause` | The share of scored runs with a correct category or root cause, and the counts |
| `Fallback` | The share of scored runs that ended with a fallback report. A high rate points at a model that does not return valid JSON, or at requests that time out. `fallback_reason` in `runs.jsonl` says which. |
| `Errors` | Runs that could not be scored. `error` in `runs.jsonl` says why. |
| `Median time`, `p90 time` | The median and the 90th percentile duration per investigation, by the nearest-rank method |
| `Median tokens` | Input plus output tokens per investigation, among the runs that report tokens |
| `Median cost`, `Total cost` | Only with a prices file |

The table per scenario shows for each model how many scored runs had a correct category, a correct root cause, or a fallback report, such as `2/3`. A scenario with `1/3` shows an inconsistent model, and a scenario that every model gets wrong may have a key fact that is too strict, or evidence that the tools do not collect.

The fields of each line in `runs.jsonl`:

| Field | Content |
| --- | --- |
| `started_at`, `scenario`, `namespace`, `alert`, `model`, `run` | Which run this is |
| `status`, `error` | `scored`, or `error` with the reason |
| `target` | The pod or the labeled object that the alert named |
| `acceptable_categories`, `key_facts` | The expected result |
| `reported_category`, `confidence` | What the report said |
| `category_correct`, `root_cause_correct`, `missing_facts` | The score |
| `fallback`, `fallback_reason` | Whether and why the agent fell back to the evidence |
| `duration_seconds`, `input_tokens`, `output_tokens`, `cost` | The duration, the tokens when reported, and the cost with a prices file |
| `iterations`, `tool_calls`, `stop_reason`, `prompt_version`, `agent_errors` | How the investigation ran |
| `summary`, `probable_root_cause` | The text that the root cause score is based on |

A `stop_reason` of `max_iterations` or `time_limit` means that the model wanted more turns or more time than the agent allows. `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` raise those limits, as [Configuration](../README.md#configuration) lists.

The CI workflow [E2E](../.github/workflows/e2e.yml) runs `make eval` with the `fake` provider for `crashloop` and `job-failure` on a kind cluster, and adds `summary.md` to the summary of the job. It checks that the harness works end to end, not the quality of a model.
