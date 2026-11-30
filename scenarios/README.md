# Failure scenarios

Each folder in this directory reproduces one common Kubernetes failure in the `demo` namespace. The scenarios trigger the demo alert rules so that the agent has real alerts to investigate, and their expected results allow automated evaluation of the agent.

| Scenario | What breaks | Expected alert | Root cause category |
| --- | --- | --- | --- |
| [crashloop](crashloop/README.md) | The app exits on start because a required environment variable is missing | `ContainerCrashLooping` | `missing_config` |
| [oomkilled](oomkilled/README.md) | The container allocates more memory than its limit allows | `ContainerOOMKilled` | `oom` |
| [imagepull](imagepull/README.md) | The image tag does not exist | `ContainerImagePullFailing` | `image_not_found` |
| [bad-config](bad-config/README.md) | The app fails on start because a ConfigMap holds an invalid value | `ContainerCrashLooping` | `invalid_config` |
| [readiness-failure](readiness-failure/README.md) | The readiness probe targets the wrong port, so the pod never becomes Ready | `PodNotReady` | `probe_misconfiguration` |

## Commands

```sh
make scenarios
make scenario NAME=crashloop
make scenario-reset
```

`make scenarios` lists the scenarios. `make scenario NAME=<name>` creates the `demo` namespace if needed and applies one scenario. Several scenarios can run at the same time. `make scenario-reset` deletes the `demo` namespace with every scenario in it.

## Folder layout

| File | Content |
| --- | --- |
| `manifest.yaml` | The Kubernetes resources for the scenario, all in the `demo` namespace |
| `README.md` | What breaks, why, and how to fix it |
| `expected.yaml` | The expected alert and root cause category |

All workloads use the `busybox` image, run as a non-root user, and request 5m of CPU and 8Mi of memory.

## Expected results

`expected.yaml` has these fields:

| Field | Meaning |
| --- | --- |
| `scenario` | The scenario name, equal to the folder name |
| `namespace` | The namespace of the failing workload |
| `workload` | The name of the failing Deployment. Pod names start with this name. |
| `alert` | The alert that the scenario is designed to trigger |
| `root_cause_category` | The root cause category the agent should report |
| `related_alerts` | Other alerts that fire for the same pod and share the root cause |

The root cause categories are defined in [categories.yaml](categories.yaml). The category `unknown` is for results where the evidence does not identify a root cause.
