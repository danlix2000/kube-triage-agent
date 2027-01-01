# no-endpoints

The `pricing-api` Service has no endpoints because its selector matches no pod, so `checkout-web`, which calls it, never becomes Ready.

## What breaks

The `pricing-api` Service selects pods labelled `app.kubernetes.io/name: pricing-api`, but the Deployment behind it was renamed to `pricing-service` and labels its pods `app.kubernetes.io/name: pricing-service`. The `pricing-service` pod runs and is Ready, but the Service matches no pod, so it has no endpoints and every connection to it is refused. `checkout-web` logs `error: cannot reach the pricing API at http://pricing-api/healthz: wget: can't connect to remote host (...): Connection refused`, and its readiness probe, which makes the same call, fails.

## Why

The selector of the Service still names the old label value `pricing-api`.

## Fix

Change the selector of the `pricing-api` Service to `app.kubernetes.io/name: pricing-service`.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ServiceWithoutReadyEndpoints` |
| Root cause category | `dependency_failure`, or `invalid_config` |
| Key facts | `pricing-api`, `selector` |

`PodNotReady` also fires for the `checkout-web` pod. Its root cause is the same.

```sh
make scenario NAME=no-endpoints
```
