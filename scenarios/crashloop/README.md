# crashloop

The `payments-api` Deployment exits on start because a required environment variable is missing.

## What breaks

The container checks for `DATABASE_URL`, logs `fatal: required environment variable DATABASE_URL is not set`, and exits with code 1. The kubelet restarts it with an increasing back-off delay, and the container stays in `CrashLoopBackOff`.

## Why

The Deployment sets `LOG_LEVEL` and `PAYMENT_PROVIDER` but not `DATABASE_URL`, which the application needs to start.

## Fix

Add `DATABASE_URL` to the container environment. A connection string usually contains a password, so reference a Kubernetes Secret with `secretKeyRef` instead of a plaintext value.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerCrashLooping` |
| Root cause category | `missing_config` |
| Key facts | `DATABASE_URL` |

```sh
make scenario NAME=crashloop
```
