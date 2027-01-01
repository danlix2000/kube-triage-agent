# Evaluation

`kube-triage eval` measures how well each model diagnoses the [failure scenarios](../scenarios/README.md). For each scenario, it applies the manifest in a namespace of its own, waits until the failure is visible, runs the investigation the same way `kube-triage investigate` does, scores the report against the expected result of the scenario, and deletes the namespace again. One run can compare several models and repeat each investigation to measure consistency.

The [chaos scenarios](#chaos-scenarios) break a healthy app while it runs, with [Chaos Mesh](https://chaos-mesh.org) experiments, instead of deploying it broken. They are closer to real incidents, and they need Chaos Mesh in the cluster.

[Results](#results) shows the measured results of a local and a hosted model on every scenario, and the weaknesses that they reveal. [validation.md](validation.md) separates these preserved results from the simulated tests in CI and from the setups that the maintainer confirmed.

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
2. **Apply.** The evaluation creates the namespace with the label `app.kubernetes.io/managed-by=kube-triage-eval` and applies `manifest.yaml` with every object moved into it. A chaos scenario applies the demo app instead, waits until it is healthy, and then applies its experiment, as [How a chaos run works](#how-a-chaos-run-works) describes.
3. **Wait.** It polls the cluster every 5 seconds, for up to 300 seconds by default, until the failure that the alert of the scenario reports is visible. The table below lists what it waits for.
4. **Investigate.** It builds the alert of the scenario for the object that fails, as `kube-triage investigate` does with `--alert-name` and `--label`, and runs the agent graph with each model in turn, all runs of one model after another. Every model investigates the same running scenario.
5. **Delete.** It removes the experiment of a chaos scenario, then deletes the namespace and waits until it is gone, also when a step fails or the evaluation is interrupted with Ctrl+C.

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

The agent stays read-only during the evaluation. Only the harness changes the cluster: it runs `kubectl apply`, `kubectl delete` for the experiment of a chaos scenario, and `kubectl delete namespace` with your kubeconfig credentials, and it deletes only namespaces that carry its label. A test in `make test` fails if any other module imports `subprocess`, which runs external commands such as kubectl. Run the evaluation on a test cluster, such as the kind cluster of this repository, never on a cluster that serves real workloads.

## Scoring

- **Category.** Correct when the reported category is in `acceptable_categories`. `unknown` is acceptable only in `container-kill`, the one scenario whose evidence does not identify the cause, as [its README](../scenarios/chaos/container-kill/README.md#why-the-expected-category-is-unknown) explains.
- **Root cause.** Correct when the probable root cause and the summary together contain every key fact, compared without regard to case. The namespace of the scenario and the alert name are removed from the text first, because the evaluation supplies them: otherwise the namespace `eval-hpa-maxed` or the alert `HorizontalPodAutoscalerMaxedOut` would match the key fact `max` without any analysis. `missing_facts` lists the facts that a report did not mention.
- **Fallback.** A report that the agent built from the evidence, because the model did not return a valid report, counts as wrong for both the category and the root cause, whatever it contains. `fallback_reason` records why, such as `the model reply could not be parsed twice` or `the model call failed: ConnectError`.
- **Errors.** A run that could not be scored is recorded with the status `error`: the scenario could not be applied, its failure did not become visible in time, or the investigation raised an error. Errors are counted on their own and left out of the accuracy, because they say nothing about the model.

`kube-triage eval` exits with code 1 when any run is an error or a namespace could not be deleted, and with code 0 otherwise, whatever the accuracy.

### Limits of the scoring

- **Key facts are text matches.** A report can name every key fact and still draw the wrong conclusion, and a correct report that paraphrases a fact, such as `24 MiB` for `24Mi`, fails. Read `probable_root_cause` in `runs.jsonl` before you trust a difference between models.
- **Short facts match inside longer words.** The fact `max` also matches `maximum` and `maxed`.
- **Few scenarios.** With 14 scenarios, one scenario changes the accuracy by about 7 percentage points. Use `--runs 3` or more, and compare models on the same scenarios.
- **Simple failures.** Each scenario has one cause in an otherwise quiet namespace. The chaos scenarios add a second workload and alerts on both, but real incidents have more noise and more symptoms. The accuracy on these scenarios does not predict the accuracy on real incidents.
- **The scenario keeps running.** Restart counts and back-off delays grow while the models investigate, so later runs see slightly different evidence than earlier runs.
- **Timing depends on the machine.** Durations include the time that the cluster takes to answer the tools. For Ollama, the first run of a model after another model includes the time to load it, which the 90th percentile shows.
- **Manual alerts.** The evaluation builds each alert itself, as `kube-triage investigate` does, so the alert carries the summary of a manual investigation instead of the annotations of the alert rule, and no severity.

## Run the evaluation

The evaluation needs the kind cluster from `make cluster`. It does not need the monitoring stack or the agent in the cluster. `hpa-maxed` needs metrics-server, which `make metrics-server` installs, and the chaos scenarios need Chaos Mesh, which `make chaos-install` installs. Without Chaos Mesh, the runs of each chaos scenario end as errors that name `make chaos-install`. Install every optional provider package with `make install`.

> [!WARNING]
> The evaluation creates and deletes namespaces with the permissions of your kubeconfig. It does not check that the selected cluster is a test cluster, and it does not ask for confirmation. `make eval` selects the context `kind-kube-triage`, unless `ARGS` contains another `--context`. `kube-triage eval` without `--context` uses `KUBE_TRIAGE_KUBE_CONTEXT` or, when this variable is empty, the current context. After `make aws-up`, the current context is the EKS cluster.

`make eval` runs `kube-triage eval` on the kind cluster and passes `ARGS` to it:

```sh
make eval ARGS="--model fake --scenario crashloop --scenario job-failure"
```

To evaluate on another test cluster, run the command itself and always pass the context of that cluster:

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
| `--wait-timeout` | `300` | Seconds to wait until the failure of a scenario is visible, and until the demo app of a chaos scenario is healthy |
| `--scenarios-dir` | `scenarios` | The directory with the scenario folders |
| `--context` | `KUBE_TRIAGE_KUBE_CONTEXT`, or the current context | The kubeconfig context. `make eval` sets `kind-kube-triage`, which a `--context` in `ARGS` overrides. |
| `--prometheus-url` | `KUBE_TRIAGE_PROMETHEUS_URL` | Prometheus for the metrics evidence. Without it, the agent investigates without metrics. |
| `--verbose`, `-v` | Off | Log the progress of the agent |

The `LLM_` variables other than the provider and the model, such as `LLM_BASE_URL`, `LLM_REGION`, and `LLM_TIMEOUT_SECONDS`, apply to every model of a run. Leave `LLM_BASE_URL` empty when you compare Ollama with a hosted provider. The agent reads them from the environment and from `.env`, as [configuration.md](configuration.md) describes.

### Fake provider

The `fake` provider needs no model and returns a fixed report with the category `unknown`, so every run scores as wrong, except the category of `container-kill`, where `unknown` is correct. Use it to check that a scenario and the harness work:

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
2. Use an alert from the table in [How a run works](#how-a-run-works). For a chaos scenario, add a folder to `scenarios/chaos/` with an `experiment.yaml` instead of a `manifest.yaml`, as [scenarios/README.md](../scenarios/README.md#add-a-chaos-scenario) describes. For an alert about a pod, the pods of the workload must have names that start with `workload`, and `alert_labels` is `{}`. For any other alert, `alert_labels` names the object, as the alert rule does, such as `{job_name: invoice-export}`.
3. Give every object in `manifest.yaml` a `metadata.namespace`, which the evaluation replaces. Objects without a namespace, such as a StorageClass, are not supported, because deleting the namespace must remove everything that the scenario created. Refer to other objects by their short names, and read the namespace at run time when a workload needs it, as `permission-denied` reads it from its ServiceAccount token mount.
4. Choose key facts that only a correct diagnosis names, such as the missing variable or the object at fault. The namespace and the alert name never count.
5. Check that the failure becomes visible and the harness works, then evaluate a model:

```sh
make eval ARGS="--model fake --scenario YOUR_SCENARIO"
make eval ARGS="--model ollama:qwen3:4b-instruct --scenario YOUR_SCENARIO --runs 3"
```

## Chaos scenarios

The [chaos scenarios](../scenarios/README.md#chaos-scenarios) in `scenarios/chaos/` share one healthy demo app, a `frontend` and a `backend` Deployment with a Service each, where the readiness probe of the frontend calls the backend. Each scenario breaks that app with one Chaos Mesh experiment:

| Scenario | Experiment | Expected alert | Acceptable categories |
| --- | --- | --- | --- |
| [backend-partition](../scenarios/chaos/backend-partition/README.md) | NetworkChaos that drops the traffic from the frontend to the backend | `PodNotReady` | `dependency_failure` |
| [memory-stress](../scenarios/chaos/memory-stress/README.md) | StressChaos that grows the memory of the backend past its limit | `ContainerOOMKilled` | `oom` |
| [container-kill](../scenarios/chaos/container-kill/README.md) | Workflow that kills the backend container every 30 seconds | `ContainerCrashLooping` | `unknown` |

### Install Chaos Mesh

`make chaos-install` installs the Chaos Mesh chart, version 2.8.9, into the `chaos-mesh` namespace of the kind cluster with [deploy/chaos-mesh/values.yaml](../deploy/chaos-mesh/values.yaml). The values configure the chaos daemon for containerd, which the nodes of kind run, turn on the namespace filter, and leave out the dashboard and the DNS server. It runs one controller and one chaos daemon on each worker node.

```sh
make chaos-install
make eval ARGS="--model fake --scenario backend-partition --scenario memory-stress --scenario container-kill"
```

`make chaos-uninstall` removes Chaos Mesh from the kind cluster without asking for confirmation. It first deletes **every** Chaos Mesh experiment in the cluster while the controller still runs, so that the controller removes the faults it injected. It then removes the release, the custom resource definitions, which Helm keeps, and the `chaos-mesh` namespace:

```sh
make chaos-uninstall
```

### How a chaos run works

1. **Prepare.** As for every scenario, a namespace `eval-<scenario>` that an interrupted evaluation left is deleted first. Chaos Mesh removes the faults of its experiments when their namespace is deleted.
2. **Deploy.** The evaluation creates the namespace with its label and the annotation `chaos-mesh.org/inject=enabled`, and applies the objects of `scenarios/chaos/demo-app.yaml` into it, without the `chaos-demo` Namespace of that file. A server-side dry run of the experiment then checks that the cluster accepts it, so a missing Chaos Mesh is reported before any wait.
3. **Wait until healthy.** It polls every 5 seconds until every Deployment of the demo app has all its replicas available, for up to `--wait-timeout` seconds.
4. **Apply the experiment.** It applies `experiment.yaml` into the namespace, and waits for the failure as the table in [How a run works](#how-a-run-works) shows.
5. **Investigate.** Every model investigates the running scenario, as for every other scenario.
6. **Remove.** It deletes the experiment with foreground deletion, so that the Schedule and PodChaos objects of a workflow are gone as well, and then deletes the namespace. Both happen also when a step fails or the evaluation is interrupted. A failed removal is reported like a namespace that could not be deleted.

### Safety limits

Chaos Mesh needs a privileged daemon on every node, so install it only in a test cluster, such as the kind cluster of this repository. The setup limits what it can reach:

- **Cluster.** `make chaos-install` and `make chaos-uninstall` work only on the kind cluster of this repository. The harness itself runs in any context that you select, as [Run the evaluation](#run-the-evaluation) warns.
- **Namespaces.** With the namespace filter, Chaos Mesh injects faults only into pods of namespaces with the annotation `chaos-mesh.org/inject=enabled`. Only the `chaos-demo` namespace of the demo app and the `eval-` namespaces of chaos scenarios carry it. `make chaos-install` refuses to install while `kube-system`, `monitoring`, `kube-triage`, or `chaos-mesh` carries it.
- **Selectors.** The experiments select pods by label only. Without a namespace in the selector, Chaos Mesh selects pods in the namespace of the experiment, which is the namespace of the scenario. The harness refuses any experiment that sets `namespaces`, `pods`, or `remoteCluster`, and it accepts only the kinds NetworkChaos, PodChaos, StressChaos, and Workflow. `make test` checks that no experiment names a protected namespace.
- **Duration.** Every experiment ends by itself after at most 10 minutes, through its `duration` or the `deadline` of its workflow, also when nobody removes it.
- **Memory.** The memory stress runs one worker that asks for at most 64MiB, in the memory cgroup of a container with a 32Mi limit. The limit stops the worker, so the experiment never takes more than 32Mi from the machine. There is no CPU stress.
- **Webhooks.** The admission webhooks of Chaos Mesh apply only to its own resources, so they never block other objects of the cluster.

### Requirements of the chaos scenarios

The memory stress needs cgroup v2, where the kubelet kills every process of a container that reaches its memory limit, so the container ends with `OOMKilled`. Docker Desktop and current Linux distributions use cgroup v2, which `docker info --format '{{.CgroupVersion}}'` shows as `2`. The network partition needs the `ip_set` kernel modules of the machine that runs Docker. The maintainer verified the scenarios with kind 0.33.0, Kubernetes 1.37, containerd 2.3, and Chaos Mesh 2.8.9 on Linux.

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
| `target` | The pod or the labelled object that the alert named |
| `acceptable_categories`, `key_facts` | The expected result |
| `reported_category`, `confidence` | What the report said |
| `category_correct`, `root_cause_correct`, `missing_facts` | The score |
| `fallback`, `fallback_reason` | Whether and why the agent fell back to the evidence |
| `duration_seconds`, `input_tokens`, `output_tokens`, `cost` | The duration, the tokens when reported, and the cost with a prices file |
| `iterations`, `tool_calls`, `stop_reason`, `prompt_version`, `agent_errors` | How the investigation ran |
| `summary`, `probable_root_cause` | The text that the root cause score is based on |

A `stop_reason` of `max_iterations` or `time_limit` means that the model wanted more turns or more time than the agent allows. `KUBE_TRIAGE_AGENT_MAX_ITERATIONS` and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` raise those limits, as [configuration.md](configuration.md#investigation-limits) lists.

The CI workflow [E2E](../.github/workflows/e2e.yml) runs `make eval` with the `fake` provider for `crashloop` and `job-failure` on a kind cluster, and adds `summary.md` to the summary of the job. It checks that the harness works end to end, not the quality of a model.

## Results

The results below come from two evaluations of all 14 scenarios, one with a small local model on a laptop CPU and one with a hosted model. They are reported as measured. The scores come from `summary.md` of each evaluation, and the notes on wrong results come from the `summary` and `probable_root_cause` that each run recorded in `runs.jsonl`. Both files of each evaluation are preserved in [evaluation/results/v0.2.0](evaluation/results/v0.2.0/), in one folder per model.

### Methodology

| Setting | Local model | Hosted model |
| --- | --- | --- |
| Model ID | `ollama:qwen3:4b-instruct` | `bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0` |
| Model | Qwen3 with 4 billion parameters, served by Ollama | Claude Haiku 4.5 on Amazon Bedrock, through a US cross-region inference profile |
| Runs per scenario | 1 | 3 |
| Runs in total | 14 | 42 |
| Hardware | A CPU-only laptop with 8 cores and no GPU | Hosted by Amazon Bedrock |
| Prompt version | `v2` | `v2` |
| Results | [ollama-qwen3-4b-instruct](evaluation/results/v0.2.0/ollama-qwen3-4b-instruct/) | [bedrock-claude-haiku-4-5](evaluation/results/v0.2.0/bedrock-claude-haiku-4-5/) |

- **Scenarios.** Both evaluations ran every scenario: the 11 scenarios in `scenarios/` and the 3 chaos scenarios.
- **No metrics evidence.** Neither evaluation had a Prometheus URL, so the agent investigated without metrics evidence. It gathered every other kind of evidence as usual. The CPU utilisation in `hpa-maxed` is part of the status of the autoscaler, which metrics-server fills, so it was still available.
- **Separate evaluations.** Each model ran in an evaluation of its own, so the two models did not investigate the same running scenarios, and details such as restart counts differ between them.
- **One run of the local model.** With one run per scenario, the results of `qwen3:4b-instruct` say nothing about its consistency, and a single scenario changes its accuracy by about 7 percentage points.
- **No cost.** No prices file was used, so the results show tokens but no cost.

### Summary per model

| Model | Runs per scenario | Runs | Category | Root cause | Fallback | Errors | Median time | p90 time | Median tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `ollama:qwen3:4b-instruct` | 1 | 14 | 57% (8/14) | 71% (10/14) | 0% (0/14) | 0 | 757.5 s | 996.5 s | 13,984 |
| `bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0` | 3 | 42 | 86% (36/42) | 100% (42/42) | 0% (0/42) | 0 | 8.3 s | 12.7 s | 12,282 |

Times and tokens are per investigation, and the times include the tool calls against the cluster. No run fell back to the report built from the evidence, and no run was an error. Two runs of `qwen3:4b-instruct`, in `container-kill` and `memory-stress`, stopped with the stop reason `context_limit`, because the conversation reached the size that `LLM_CONTEXT_WINDOW` allows for Ollama. Both reports were wrong.

A root cause score of 100% means that every Haiku report named the key facts of its scenario. Key facts are text matches, so the score does not prove that every conclusion was right, as the note below the table of [wrong results](#wrong-results) shows.

### Results per scenario

Each cell shows how many scored runs had a correct category or root cause.

| Scenario | `qwen3:4b-instruct` category | `qwen3:4b-instruct` root cause | Haiku 4.5 category | Haiku 4.5 root cause |
| --- | --- | --- | --- | --- |
| bad-config | 0/1 | 1/1 | 3/3 | 3/3 |
| crashloop | 1/1 | 1/1 | 3/3 | 3/3 |
| dependency-failure | 1/1 | 1/1 | 3/3 | 3/3 |
| hpa-maxed | 0/1 | 0/1 | 3/3 | 3/3 |
| imagepull | 1/1 | 1/1 | 3/3 | 3/3 |
| job-failure | 0/1 | 1/1 | 3/3 | 3/3 |
| no-endpoints | 1/1 | 0/1 | 3/3 | 3/3 |
| oomkilled | 1/1 | 1/1 | 3/3 | 3/3 |
| permission-denied | 1/1 | 1/1 | 3/3 | 3/3 |
| pvc-pending | 1/1 | 1/1 | 1/3 | 3/3 |
| readiness-failure | 1/1 | 1/1 | 3/3 | 3/3 |
| backend-partition | 0/1 | 1/1 | 2/3 | 3/3 |
| container-kill | 0/1 | 0/1 | 0/3 | 3/3 |
| memory-stress | 0/1 | 0/1 | 3/3 | 3/3 |

### Wrong results

Every scenario in which a model got the category or the root cause wrong at least once:

| Scenario | Model | Wrong | Reported category | Note |
| --- | --- | --- | --- | --- |
| bad-config | `qwen3:4b-instruct` | Category | `missing_config` | The report names `WORKER_CONCURRENCY` and its value `ten`, which the application rejects. The value is present but invalid, which is `invalid_config`. |
| hpa-maxed | `qwen3:4b-instruct` | Both | `unknown`, with low confidence | The report states that the autoscaler is at its maximum, but blames CPU metrics that the autoscaler could not retrieve from its pods, and does not name `search-indexer`. |
| job-failure | `qwen3:4b-instruct` | Category | `invalid_config` | The report finds the 3 invoices with a negative total in batch 2026-11 and calls the check that rejects them application configuration. The Job fails on its input data, not on its configuration. |
| no-endpoints | `qwen3:4b-instruct` | Root cause | `dependency_failure`, which is correct | The report finds that no pod carries the label `app.kubernetes.io/name: pricing-api`, but concludes that no pricing-api pods run. It does not name the selector of the Service, which misses the running `pricing-service` pod. |
| backend-partition | `qwen3:4b-instruct` | Category | `probe_misconfiguration` | The report claims that the backend does not serve `/healthz`. The backend serves it and stays ready. The network partition drops the traffic from the frontend, so the probe of the frontend times out. |
| container-kill | `qwen3:4b-instruct` | Both | `probe_misconfiguration` | The first model turn asked for 5 tools, and the conversation then reached its size limit. The report blames a failing readiness probe for the restarts of the backend, although a readiness probe never restarts a container, and does not mention exit code 137. |
| memory-stress | `qwen3:4b-instruct` | Both | `dependency_failure` | This run also stopped with `context_limit` after 5 tool calls in the first turn. The report blames a deleted Service named `backend-service`, which the demo app does not have, and mentions neither the 32Mi limit nor `OOMKilled`. |
| pvc-pending | Haiku 4.5 | Category in 2 of 3 runs | `missing_config` in runs 1 and 3, `storage` in run 2 | All three reports name the claim `ledger-data` and the missing StorageClass `fast-ssd`. Runs 1 and 3 still chose `missing_config`, although the description of `storage` names a StorageClass that does not exist. |
| backend-partition | Haiku 4.5 | Category in 1 of 3 runs | `probe_misconfiguration` in run 3, `dependency_failure` in runs 1 and 2 | Run 3 saw the probe time out while the backend had a ready endpoint, and concluded that the health check path did not work. Run 2 found the NetworkChaos experiment and named it. |
| container-kill | Haiku 4.5 | Category in 3 of 3 runs | `oom` | Every report names exit code 137 and the 32Mi limit, then reads the exit code as an out-of-memory kill. The container ends with the reason `Error`, not `OOMKilled`, as [its README](../scenarios/chaos/container-kill/README.md#why-the-expected-category-is-unknown) explains, so the evidence does not identify the cause. |

A correct score can also hide a weak conclusion. Haiku run 1 of `no-endpoints` scored a correct root cause because it mentions the selector, but it concludes that the pricing-api Deployment is missing, much like the `qwen3:4b-instruct` report that scored as wrong. Runs 2 and 3 name the selector that does not match the `pricing-service` pod.

### Known limitations

The results show these systematic weaknesses of the agent with prompt version `v2` and without metrics evidence:

- **A neighbouring category.** A model can describe the cause correctly and still choose the category next to the right one. `qwen3:4b-instruct` chose `missing_config` instead of `invalid_config` in `bad-config`, where the value is present but invalid, and Haiku chose `missing_config` instead of `storage` in 2 of 3 runs of `pvc-pending`. The root cause was correct in all of these runs, so the category is the weaker part of these reports.
- **The cause instead of the failure type.** `job_failure` names a type of failure, while most other categories name a cause. Given a Job whose logs show why it failed, `qwen3:4b-instruct` chose the cause category `invalid_config`, although the Job rejected its input data, not its configuration. Haiku chose `job_failure` in all 3 runs.
- **Blaming the probe.** A failing readiness probe is not always a probe problem. In `backend-partition`, the probe of the frontend calls a healthy backend and times out because of the network partition. Both models chose `probe_misconfiguration` there, `qwen3:4b-instruct` in its only run and Haiku in 1 of 3 runs. In these reports, the models treated the failing probe as the fault instead of asking why it fails.
- **A specific category instead of `unknown`.** When the evidence does not show the cause, the correct category is `unknown`. In `container-kill`, Haiku reported exit code 137 correctly in every run, and still chose `oom` with high confidence every time, although the container was not OOMKilled. Confidence does not mark these mistakes: 11 of the 12 runs with a wrong category reported high confidence, as did all 44 runs with a correct category. The one low confidence was the `unknown` of `qwen3:4b-instruct` in `hpa-maxed`, where the evidence did show the cause.
- **Inconsistent categories across runs.** The same model can choose different categories for the same scenario. Haiku chose `missing_config` twice and `storage` once in `pvc-pending`, for reports that state the same cause in nearly the same words, and `dependency_failure` twice and `probe_misconfiguration` once in `backend-partition`. The root cause was correct in all six runs. The agent investigates each alert once, so a single report can land on either category. The results of `qwen3:4b-instruct`, with one run per scenario, cannot show this.

### Open questions

The expected results of two scenarios may be too strict:

- **pvc-pending.** Should `missing_config` be acceptable? Every Haiku report identified the StorageClass `fast-ssd` that does not exist, and a StorageClass that a claim names but that does not exist can be read as missing configuration. The descriptions in [scenarios/categories.yaml](../scenarios/categories.yaml) assign it to `storage`, so the alternative is a description of `missing_config` that limits it to the configuration of the application.
- **job-failure.** Should a Job that fails on its input data accept a cause category? No category describes input data that the application rejects, so `job_failure` is the only category that fits, and `qwen3:4b-instruct` chose `invalid_config` instead. A category for rejected input data, or an `invalid_config` that covers it, would change what the scenario expects.
