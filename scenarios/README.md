# Failure scenarios

Each folder in this directory reproduces one common Kubernetes failure in the `demo` namespace. The scenarios trigger the demo alert rules, so that the agent has real alerts to investigate in a demo or a test, and their expected results allow automated evaluation of the agent with `make eval`, as [docs/evaluation.md](../docs/evaluation.md) describes. The [Demo scenarios](../README.md#demo-scenarios) table in the README lists each scenario with what breaks, its expected alert, and its root cause category, and shows the commands that apply them.

## Scenarios

| Scenario | Expected alert | Root cause category | Acceptable categories | Key facts |
| --- | --- | --- | --- | --- |
| [crashloop](crashloop/README.md) | `ContainerCrashLooping` | `missing_config` | `missing_config` | `DATABASE_URL` |
| [oomkilled](oomkilled/README.md) | `ContainerOOMKilled` | `oom` | `oom` | `24Mi` |
| [imagepull](imagepull/README.md) | `ContainerImagePullFailing` | `image_not_found` | `image_not_found` | `1.38.99` |
| [bad-config](bad-config/README.md) | `ContainerCrashLooping` | `invalid_config` | `invalid_config` | `WORKER_CONCURRENCY` |
| [readiness-failure](readiness-failure/README.md) | `PodNotReady` | `probe_misconfiguration` | `probe_misconfiguration` | `readiness`, `8080` |
| [pvc-pending](pvc-pending/README.md) | `PersistentVolumeClaimPending` | `storage` | `storage` | `ledger-data`, `fast-ssd` |
| [job-failure](job-failure/README.md) | `JobFailed` | `job_failure` | `job_failure` | `invoice-export`, `negative total` |
| [no-endpoints](no-endpoints/README.md) | `ServiceWithoutReadyEndpoints` | `dependency_failure` | `dependency_failure`, `invalid_config` | `pricing-api`, `selector` |
| [permission-denied](permission-denied/README.md) | `ContainerCrashLooping` | `permission_denied` | `permission_denied` | `inventory-sync`, `configmaps` |
| [dependency-failure](dependency-failure/README.md) | `PodNotReady` | `dependency_failure` | `dependency_failure` | `inventory-service` |
| [hpa-maxed](hpa-maxed/README.md) | `HorizontalPodAutoscalerMaxedOut` | `scaling_limit` | `scaling_limit` | `search-indexer`, `max` |

`hpa-maxed` needs metrics-server, because the autoscaler reads CPU usage from the metrics API. `make metrics-server` installs it into the kind cluster with chart version 3.14.0, and `make scenario NAME=hpa-maxed` stops with a hint while the metrics API is missing. The load of the scenario is capped by a CPU limit of 20m per pod.

Node pressure has no scenario. Reproducing memory, disk, or process ID pressure means exhausting that resource on a node, and the nodes of kind share the memory, disk, and process table of the machine that runs them, so the scenario would strain that machine. The `NodeNotReady` and `NodeUnderPressure` rules and their evidence are covered by unit tests instead.

## Folder layout

| File | Content |
| --- | --- |
| `manifest.yaml` | The Kubernetes resources for the scenario, all in the `demo` namespace |
| `README.md` | What breaks, why, how to fix it, and the expected result |
| `expected.yaml` | The expected alert, the root cause categories, and the key facts |

Most workloads use the `busybox` image. `permission-denied` uses `curlimages/curl`, because it needs an HTTPS client that shows the response of the Kubernetes API. Every container runs as a non-root user without privileges, requests 5m or 10m of CPU and 8Mi or 16Mi of memory, and sets a memory limit.

## Expected results

`expected.yaml` has these fields:

| Field | Meaning |
| --- | --- |
| `scenario` | The scenario name, equal to the folder name |
| `namespace` | The namespace of the failing workload |
| `workload` | The name of the failing Deployment or Job. Pod names start with this name. |
| `alert` | The alert that the scenario is designed to trigger |
| `alert_labels` | The labels that name the object of the alert when it is not a pod, as the alert rule sets them, such as `{job_name: invoice-export}`. `{}` for an alert about a pod of the workload. The evaluation passes them to the investigation. |
| `root_cause_category` | The root cause category the agent should report |
| `acceptable_categories` | Every category that a correct report may name, including `root_cause_category`. A second category is listed where the evidence supports two readings, such as a Service selector that is both a broken dependency for its clients and a wrong value. |
| `key_facts` | Text that the probable root cause and the summary of a correct report contain, matched without regard to case, such as the name of the missing variable or of the object at fault. Each key fact appears in `manifest.yaml`, so the evidence tools can find it. |
| `related_alerts` | Other alerts that the scenario triggers and that share the root cause |

The root cause categories are defined in [categories.yaml](categories.yaml). The category `unknown` is for results where the evidence does not identify a root cause, so it is never acceptable.

## Investigate a scenario from your terminal

`kube-triage investigate` runs the agent on a pod, or with `--label` on the object that an alert names, such as a Job, a claim, an autoscaler, or a Service. `--alert-name` selects the evidence, as the matching alert would. For example, for `job-failure` and `no-endpoints`:

```sh
uv run kube-triage investigate --context kind-kube-triage --namespace demo \
  --alert-name JobFailed --label job_name=invoice-export
uv run kube-triage investigate --context kind-kube-triage --namespace demo \
  --alert-name ServiceWithoutReadyEndpoints --label service=pricing-api
```

With `LLM_PROVIDER=fake`, the command needs no model, and `--verbose` logs the evidence that the agent gathered, such as `Gathered 2 evidence records: job_status, namespace_events`.

## Add a scenario

Create a folder with the three files above, using a Deployment or a Job in the `demo` namespace with the label `app.kubernetes.io/name` set to its name, and add a row to the tables in this file and in the README. `make test` checks that every folder has the three files, that `expected.yaml` names a known alert and acceptable categories, that `alert_labels` names an object of the manifest, that every key fact appears in the manifest, that the README states the expected result, that the manifest deploys the workload into the `demo` namespace, and that every container runs without root and sets resource requests and a memory limit.

Then check that the evaluation can run the scenario in a namespace of its own, which needs the kind cluster:

```sh
make eval ARGS="--model fake --scenario YOUR_SCENARIO"
```

[docs/evaluation.md](../docs/evaluation.md#add-a-scenario) lists what the evaluation needs from a scenario.
