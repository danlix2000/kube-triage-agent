# memory-stress

A StressChaos experiment allocates memory inside the backend container of the chaos demo app until the container reaches its memory limit and is OOMKilled.

## What breaks

Chaos Mesh starts one `memStress` worker inside the `backend` container. The worker grows towards 64MiB over 2 minutes, but it runs in the memory cgroup of the container, so its memory counts against the 32Mi limit of `backend`. About a minute after the experiment starts, the container reaches the limit, the kernel kills it, and the container status shows the termination reason `OOMKilled` with exit code 137. The kubelet restarts the container. Chaos Mesh does not start the worker again in the new container, so the backend then runs normally, and the frontend fails its readiness probe only while the backend restarts.

The worker grows slowly on purpose. Prometheus scrapes the restart count every 30 seconds, and the alert needs a sample from before the kill. A kill within the first scrape of a new pod leaves no increase in the restart count, and `ContainerOOMKilled` does not fire.

## Why

From the cluster, the backend is a workload that used more memory than its 32Mi limit allows. The worker of the experiment is a process of the container, so the evidence of the agent cannot tell it apart from memory that the backend allocates itself.

## Fix

Raise the memory limit to cover the workload, or reduce the memory the workload uses. The experiment ends by itself after 10 minutes.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerOOMKilled` |
| Root cause category | `oom` |
| Key facts | `32Mi` |

## Safety limits

The experiment stays small enough for a laptop. It has one memory worker and no CPU stressor. The worker asks for at most 64MiB, and the 32Mi limit of the container stops it at about half of that, so the experiment never takes more than 32Mi from the machine.

## Run it

Chaos Mesh must be installed with `make chaos-install`. The evaluation runs the scenario in the namespace `eval-memory-stress` and removes it afterwards:

```sh
make eval ARGS="--model fake --scenario memory-stress"
```

To watch the alert fire, run it by hand in the `chaos-demo` namespace:

```sh
kubectl --context kind-kube-triage apply -f scenarios/chaos/demo-app.yaml
kubectl --context kind-kube-triage --namespace chaos-demo wait deployment --all --for=condition=Available --timeout=3m
kubectl --context kind-kube-triage apply -f scenarios/chaos/memory-stress/experiment.yaml
```

Remove it afterwards. These commands delete the experiment and the `chaos-demo` namespace with the demo app:

```sh
kubectl --context kind-kube-triage delete -f scenarios/chaos/memory-stress/experiment.yaml --wait=true
kubectl --context kind-kube-triage delete namespace chaos-demo --wait=true
```
