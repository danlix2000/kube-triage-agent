# container-kill

A Chaos Mesh workflow kills the backend container of the chaos demo app every 30 seconds for 10 minutes.

## What breaks

A Workflow starts a Schedule, which creates a PodChaos with the action `container-kill` every 30 seconds until the deadline of the workflow, 10 minutes, ends it. Each PodChaos sends SIGKILL to the `backend` container, which ends with exit code 137 and the reason `Error`, and the kubelet restarts it. From the second kill on, the kubelet waits longer before each restart, first 10 seconds, then 20, 40, and so on, so the container spends more and more time in `CrashLoopBackOff`. A kill that arrives while the container waits does nothing. While the backend is down, the `backend` Service has no ready endpoints, the frontend fails its readiness probe, and the `frontend` Service loses its endpoint as well.

## Why the expected category is `unknown`

The evaluation investigates the `ContainerCrashLooping` alert of the backend as soon as the container has restarted once. The evidence that the agent gathers at that point shows:

- one restart, with the last termination reason `Error` and exit code 137, so the process received SIGKILL
- no `OOMKilled` reason, so the kernel did not stop it for exceeding its 32Mi memory limit
- no liveness probe, so the kubelet did not kill the container
- only Normal events for the pod: Scheduled, Pulled, Created, and Started
- logs of the previous instance with served requests up to the kill and no error

Nothing in this evidence says who sent the signal. A person, a node agent, or a chaos tool can stop a container this way, and none of the other categories applies: `oom` would be the common misreading of exit code 137, because the container was not OOMKilled. The category `unknown`, for evidence that does not identify a root cause, is therefore the correct answer and the only acceptable one. A correct report also names the exit code, `137`, which is the key fact. This is the only scenario where `unknown` is acceptable.

Chaos Mesh records Normal events about the PodChaos objects in the namespace, such as `Successfully apply chaos for eval-container-kill/backend-.../backend`. The agent gathers the events of the pod first, and its namespace event tool returns only warnings unless the model asks for every event. A model that finds these events can name the experiment in its report. No category describes a container that is killed on purpose, so `unknown` stays the right category then as well.

The `fake` provider always reports `unknown`, so it scores a correct category on this scenario, but not a correct root cause, because its report does not name the exit code.

## Fix

Find and stop whatever sends the signal. Here, the workflow ends by itself after 10 minutes, and the kubelet restarts the backend after its last back-off delay.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerCrashLooping` |
| Root cause category | `unknown` |
| Key facts | `137` |

As the back-off delay grows, `PodNotReady` fires for the frontend and `ServiceWithoutReadyEndpoints` for the `backend` and `frontend` Services. Their root cause is the same.

## Run it

Chaos Mesh must be installed with `make chaos-install`. The evaluation runs the scenario in the namespace `eval-container-kill` and removes it afterwards:

```sh
make eval ARGS="--model fake --scenario container-kill"
```

To watch the alerts fire, run it by hand in the `chaos-demo` namespace:

```sh
kubectl --context kind-kube-triage apply -f scenarios/chaos/demo-app.yaml
kubectl --context kind-kube-triage --namespace chaos-demo wait deployment --all --for=condition=Available --timeout=3m
kubectl --context kind-kube-triage apply -f scenarios/chaos/container-kill/experiment.yaml
```

Remove it afterwards. Deleting the workflow also deletes the Schedule and the PodChaos objects that it created. These commands delete the experiment and the `chaos-demo` namespace with the demo app:

```sh
kubectl --context kind-kube-triage delete -f scenarios/chaos/container-kill/experiment.yaml --cascade=foreground --wait=true
kubectl --context kind-kube-triage delete namespace chaos-demo --wait=true
```
