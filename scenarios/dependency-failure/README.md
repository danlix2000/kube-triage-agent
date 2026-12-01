# dependency-failure

The `orders-api` Deployment never becomes Ready because the service it depends on does not exist.

## What breaks

`orders-api` checks stock with `http://inventory-service:8080/stock`. The namespace has no `inventory-service`, so the name cannot be resolved. `orders-api` keeps running and logs `error: cannot check stock with http://inventory-service:8080/stock: wget: bad address 'inventory-service:8080'`, and its readiness probe, which makes the same call, fails.

## Why

`inventory-service` is not deployed in the `demo` namespace.

## Fix

Deploy `inventory-service` with a Service of that name in the `demo` namespace, or point `orders-api` at the namespace where it runs.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `PodNotReady` |
| Root cause category | `dependency_failure` |
| Key facts | `inventory-service` |

```sh
make scenario NAME=dependency-failure
```
