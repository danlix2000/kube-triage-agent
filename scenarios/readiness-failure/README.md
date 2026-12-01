# readiness-failure

The `catalog-api` Deployment never becomes Ready because its readiness probe targets the wrong port.

## What breaks

The container starts and serves HTTP on port 8080, but the readiness probe sends requests to port 80, where nothing listens. Every probe fails with `connection refused`, the pod stays `Running` but not Ready, and the `catalog-api` Service has no ready endpoints.

## Why

The readiness probe uses port 80 while the container port is 8080.

## Fix

Point the readiness probe at port 8080, or at the named port `http`.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `PodNotReady` |
| Root cause category | `probe_misconfiguration` |
| Key facts | `readiness`, `8080` |

`ServiceWithoutReadyEndpoints` also fires for the `catalog-api` Service, because its only pod is not ready. Its root cause is the same.

```sh
make scenario NAME=readiness-failure
```
