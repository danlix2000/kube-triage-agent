# Failure scenarios

Each folder in this directory reproduces one common Kubernetes failure in the `demo` namespace. The scenarios trigger the demo alert rules, so that the agent has real alerts to investigate in a demo or a test, and their expected results allow automated evaluation of the agent. The [Demo scenarios](../README.md#demo-scenarios) table in the README lists each scenario with what breaks, its expected alert, and its root cause category, and shows the commands that apply them.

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

## Add a scenario

Create a folder with the three files above, using a Deployment in the `demo` namespace with the label `app.kubernetes.io/name` set to its name, and add a row to the table in the README. `make test` checks that every folder has the three files, that `expected.yaml` names a known alert and category, that the manifest deploys the workload into the `demo` namespace, and that every container sets resource requests and a memory limit.
