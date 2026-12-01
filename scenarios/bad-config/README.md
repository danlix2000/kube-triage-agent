# bad-config

The `orders-worker` Deployment fails on start because its ConfigMap holds an invalid value.

## What breaks

The container loads its environment from the `orders-worker-config` ConfigMap. It logs `fatal: invalid value for WORKER_CONCURRENCY: "ten" is not a positive integer` and exits with code 1. The kubelet restarts it with an increasing back-off delay, and the container stays in `CrashLoopBackOff`.

## Why

The ConfigMap sets `WORKER_CONCURRENCY` to `ten`. The application expects a number.

## Fix

Set `WORKER_CONCURRENCY` in the ConfigMap to a positive integer, such as `10`, and restart the Deployment.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerCrashLooping` |
| Root cause category | `invalid_config` |
| Key facts | `WORKER_CONCURRENCY` |

```sh
make scenario NAME=bad-config
```
