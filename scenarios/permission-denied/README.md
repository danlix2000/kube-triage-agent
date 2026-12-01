# permission-denied

The `inventory-sync` Deployment crashes on start because its ServiceAccount has no permission to list ConfigMaps.

## What breaks

The container lists the ConfigMaps of the `demo` namespace through the Kubernetes API with the token of the `inventory-sync` ServiceAccount. The API answers `403 Forbidden`, the container logs `configmaps is forbidden: User "system:serviceaccount:demo:inventory-sync" cannot list resource "configmaps" in API group "" in the namespace "demo"` and exits with code 1. The kubelet restarts it with an increasing back-off delay, and the container stays in `CrashLoopBackOff`.

## Why

No Role or ClusterRole is bound to the `inventory-sync` ServiceAccount, so it may not list ConfigMaps.

## Fix

Create a Role that allows `get` and `list` on `configmaps` in the `demo` namespace, and a RoleBinding that grants it to the `inventory-sync` ServiceAccount.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerCrashLooping` |
| Root cause category | `permission_denied` |
| Key facts | `inventory-sync`, `configmaps` |

This scenario uses the `curlimages/curl` image, because it needs an HTTPS client that shows the response of the API.

```sh
make scenario NAME=permission-denied
```
