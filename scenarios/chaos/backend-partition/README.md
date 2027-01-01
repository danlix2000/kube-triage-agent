# backend-partition

A NetworkChaos experiment cuts the frontend of the chaos demo app off from its backend, so the frontend fails its readiness probe while both pods keep running.

## What breaks

For 10 minutes, Chaos Mesh drops every packet from the `frontend` pod to the `backend` pod. The backend stays ready, and its Service keeps its endpoint. The frontend still resolves `backend`, but every request times out: it logs `error: cannot fetch the stock data from http://backend:8080/stock: wget: download timed out`, and its readiness probe, which calls `http://backend:8080/healthz`, fails with `wget: download timed out`. The frontend becomes not ready, and the `frontend` Service loses its only endpoint.

## Why

The network path from the frontend to the backend is broken, as when a NetworkPolicy, a firewall rule, or a network fault blocks the traffic between two services. The evidence that the agent gathers first shows a frontend that cannot reach a healthy backend. It does not show the experiment, because Chaos Mesh records only Normal events about it in the namespace, which the agent sees only if the model asks for every event of the namespace.

## Fix

Restore the network path between the two pods. The experiment ends by itself after 10 minutes.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `PodNotReady` |
| Root cause category | `dependency_failure` |
| Key facts | `backend` |

`ServiceWithoutReadyEndpoints` also fires for the `frontend` Service, because its only pod is not ready. Its root cause is the same.

## Run it

Chaos Mesh must be installed with `make chaos-install`. The evaluation runs the scenario in the namespace `eval-backend-partition` and removes it afterwards:

```sh
make eval ARGS="--model fake --scenario backend-partition"
```

To watch the alerts fire, run it by hand in the `chaos-demo` namespace:

```sh
kubectl --context kind-kube-triage apply -f scenarios/chaos/demo-app.yaml
kubectl --context kind-kube-triage --namespace chaos-demo wait deployment --all --for=condition=Available --timeout=3m
kubectl --context kind-kube-triage apply -f scenarios/chaos/backend-partition/experiment.yaml
```

Remove it afterwards. These commands delete the experiment and the `chaos-demo` namespace with the demo app:

```sh
kubectl --context kind-kube-triage delete -f scenarios/chaos/backend-partition/experiment.yaml --wait=true
kubectl --context kind-kube-triage delete namespace chaos-demo --wait=true
```
