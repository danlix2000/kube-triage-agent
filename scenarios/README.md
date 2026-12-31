# Failure scenarios

The repository contains fourteen failure scenarios: eleven that deploy a broken workload and three that break a healthy application with a [Chaos Mesh](#chaos-scenarios) experiment. They simulate incidents and trigger the demo alert rules, so that the agent has real alerts to investigate. Their expected results allow the automated evaluation of the agent with `make eval`, as [docs/evaluation.md](../docs/evaluation.md) describes.

## Scenarios

Each folder in this directory, except `chaos`, reproduces one common Kubernetes failure in the `demo` namespace:

| Scenario | What breaks | Expected alert | Expected category and key facts |
| --- | --- | --- | --- |
| [crashloop](crashloop/README.md) | The app exits on start because a required environment variable is missing | `ContainerCrashLooping` | `missing_config` with `DATABASE_URL` |
| [oomkilled](oomkilled/README.md) | The container allocates more memory than its limit allows | `ContainerOOMKilled` | `oom` with `24Mi` |
| [imagepull](imagepull/README.md) | The image tag does not exist | `ContainerImagePullFailing` | `image_not_found` with `1.38.99` |
| [bad-config](bad-config/README.md) | The app fails on start because a ConfigMap holds an invalid value | `ContainerCrashLooping` | `invalid_config` with `WORKER_CONCURRENCY` |
| [readiness-failure](readiness-failure/README.md) | The readiness probe targets the wrong port, so the pod never becomes ready | `PodNotReady` | `probe_misconfiguration` with `readiness` and `8080` |
| [pvc-pending](pvc-pending/README.md) | A PersistentVolumeClaim requests a StorageClass that does not exist, so its pod is never scheduled | `PersistentVolumeClaimPending` | `storage` with `ledger-data` and `fast-ssd` |
| [job-failure](job-failure/README.md) | A Job rejects its input on every attempt until it reaches its backoff limit | `JobFailed` | `job_failure` with `invoice-export` and `negative total` |
| [no-endpoints](no-endpoints/README.md) | A Service selector matches no pod, so a client that calls the Service never becomes ready | `ServiceWithoutReadyEndpoints` | `dependency_failure` or `invalid_config`, with `pricing-api` and `selector` |
| [permission-denied](permission-denied/README.md) | The ServiceAccount of an app may not list ConfigMaps, so the app exits with a Forbidden error | `ContainerCrashLooping` | `permission_denied` with `inventory-sync` and `configmaps` |
| [dependency-failure](dependency-failure/README.md) | An app cannot resolve the service it depends on, so it never becomes ready | `PodNotReady` | `dependency_failure` with `inventory-service` |
| [hpa-maxed](hpa-maxed/README.md) | An autoscaler runs at its maximum replicas and still cannot reach its CPU target | `HorizontalPodAutoscalerMaxedOut` | `scaling_limit` with `search-indexer` and `max` |

The evaluation accepts every category in the last column. The first one is the expected one. [Expected results](#expected-results) describes how the categories and the key facts are used.

`hpa-maxed` needs metrics-server, because the autoscaler reads CPU usage from the metrics API. `make metrics-server` installs it into the kind cluster with chart version 3.14.0, and `make scenario NAME=hpa-maxed` stops with a hint while the metrics API is missing. The load of the scenario is capped by a CPU limit of 20m per pod.

Node pressure has no scenario. Reproducing memory, disk, or process ID pressure means exhausting that resource on a node, and the nodes of kind share the memory, disk, and process table of the machine that runs them, so the scenario would strain that machine. The `NodeNotReady` and `NodeUnderPressure` rules and their evidence are covered by unit tests instead.

## Run a scenario

The commands depend on the path:

- **Paths A and B.** `make scenarios` lists the scenarios, `make scenario NAME=crashloop` applies one, and `make scenario-reset` deletes the `demo` namespace with every scenario in it. In Path A, the alert reaches the agent about two minutes after the scenario starts. In Path B, investigate the object of the scenario from your terminal, as [Investigate a scenario from your terminal](#investigate-a-scenario-from-your-terminal) shows.
- **Path C.** Apply the manifests with kubectl, as [Path C](../docs/path-c-eks-bedrock.md#trigger-a-demo-incident) shows. The alert reaches the agent about two minutes later.
- **Path D.** The `make scenario` targets work only on the kind cluster. Apply a manifest to a test cluster with `kubectl create namespace demo` and `kubectl apply -f scenarios/crashloop/manifest.yaml`. The triage rules of the chart then fire after their durations of 2 to 15 minutes. [Send a test alert](../docs/existing-cluster.md#send-a-test-alert) shows a smaller test workload.

The chaos scenarios run on the kind cluster of Paths A and B only.

## Chaos scenarios

The folders in `chaos/` break a healthy app while it runs, with a [Chaos Mesh](https://chaos-mesh.org) experiment, instead of deploying it broken. They share the demo app in [chaos/demo-app.yaml](chaos/demo-app.yaml): a `frontend` and a `backend` Deployment with a Service each, in the `chaos-demo` namespace. The backend serves stock data with the busybox web server, and the frontend fetches it every 10 seconds and is ready only while its readiness probe can call the backend.

| Scenario | Experiment | Expected alert | Expected category and key facts |
| --- | --- | --- | --- |
| [backend-partition](chaos/backend-partition/README.md) | NetworkChaos that drops the traffic from the frontend to the backend for 10 minutes | `PodNotReady` | `dependency_failure` with `backend` |
| [memory-stress](chaos/memory-stress/README.md) | StressChaos that grows the memory of the backend past its 32Mi limit, for at most 10 minutes | `ContainerOOMKilled` | `oom` with `32Mi` |
| [container-kill](chaos/container-kill/README.md) | Workflow that kills the backend container every 30 seconds for 10 minutes | `ContainerCrashLooping` | `unknown` with `137` |

The evidence of `container-kill` shows a container stopped by SIGKILL, but not who sent the signal, so `unknown` is the expected category there, as [its README](chaos/container-kill/README.md#why-the-expected-category-is-unknown) explains. It is the only scenario where `unknown` is acceptable.

### Set up Chaos Mesh

`make chaos-install` installs Chaos Mesh 2.8.9 into the `chaos-mesh` namespace of the kind cluster, configured for containerd, and `make chaos-uninstall` removes it again with every experiment and its custom resource definitions. `make eval` then runs the chaos scenarios like the others, in a namespace `eval-<scenario>` of their own:

```sh
make chaos-install
make eval ARGS="--model fake --scenario backend-partition"
```

The README of each scenario also shows how to run it by hand in the `chaos-demo` namespace, to watch its alerts fire. [docs/evaluation.md](../docs/evaluation.md#how-a-chaos-run-works) describes each step of a chaos run.

### Safety limits

- Chaos Mesh injects faults only into namespaces with the annotation `chaos-mesh.org/inject=enabled`. The `chaos-demo` namespace of the demo app and the `eval-` namespaces of the chaos scenarios carry it, and `make chaos-install` refuses to install while `kube-system`, `monitoring`, `kube-triage`, or `chaos-mesh` carries it.
- The experiments select pods by label and name no namespace, so Chaos Mesh selects pods only in the namespace of the experiment. The evaluation refuses an experiment that sets `namespaces`, `pods`, or `remoteCluster`.
- Every experiment ends by itself after at most 10 minutes.
- The memory stress has one worker that asks for at most 64MiB and runs inside a container with a 32Mi memory limit, which caps it. There is no CPU stress.
- Chaos Mesh runs a privileged daemon on every node, so install it only in a test cluster, such as the kind cluster of this repository.

## Folder layout

| File | Content |
| --- | --- |
| `manifest.yaml` | The Kubernetes resources for the scenario, all in the `demo` namespace |
| `README.md` | What breaks, why, how to fix it, and the expected result |
| `expected.yaml` | The expected alert, the root cause categories, and the key facts |

A chaos scenario has an `experiment.yaml` with one Chaos Mesh experiment in the `chaos-demo` namespace instead of `manifest.yaml`, and its README also shows how to run it.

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

The root cause categories are defined in [categories.yaml](categories.yaml). The category `unknown` is for results where the evidence does not identify a root cause, so it is acceptable only in `container-kill`, whose evidence does not show what killed the container.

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

Create a folder with the three files above, using a Deployment or a Job in the `demo` namespace with the label `app.kubernetes.io/name` set to its name, add a row to the table in [Scenarios](#scenarios), and name the scenario in the category table of the [README](../README.md#supported-incident-categories). `make test` checks that every folder has the three files, that `expected.yaml` names a known alert and acceptable categories, that `alert_labels` names an object of the manifest, that every key fact appears in the manifest, that the README states the expected result, that the manifest deploys the workload into the `demo` namespace, and that every container runs without root and sets resource requests and a memory limit.

Then check that the evaluation can run the scenario in a namespace of its own, which needs the kind cluster:

```sh
make eval ARGS="--model fake --scenario YOUR_SCENARIO"
```

[docs/evaluation.md](../docs/evaluation.md#add-a-scenario) lists what the evaluation needs from a scenario.

## Add a chaos scenario

Create a folder in `chaos/` with an `experiment.yaml`, a `README.md`, and an `expected.yaml` whose `namespace` is `chaos-demo` and whose `workload` is `frontend` or `backend`. The experiment is a NetworkChaos, PodChaos, StressChaos, or Workflow in the `chaos-demo` namespace that selects pods of the demo app with `labelSelectors` only, and that ends by itself through a `duration`, or a `deadline` for each template of a workflow, of at most 10 minutes. `make test` checks these rules, the limits of a memory stress, and that the README states the expected result and the commands to run the scenario. Add a row to the table in [Chaos scenarios](#chaos-scenarios) and to the table in [docs/evaluation.md](../docs/evaluation.md#chaos-scenarios), and name the scenario in the category table of the [README](../README.md#supported-incident-categories). Then check the scenario on the kind cluster with Chaos Mesh installed:

```sh
make eval ARGS="--model fake --scenario YOUR_SCENARIO"
```
