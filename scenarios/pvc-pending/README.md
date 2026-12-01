# pvc-pending

The `ledger-db` Deployment never starts because its PersistentVolumeClaim requests a StorageClass that does not exist.

## What breaks

The `ledger-data` claim requests the StorageClass `fast-ssd`. The cluster has no StorageClass with that name, so the claim stays `Pending` and its events show `ProvisioningFailed: storageclass.storage.k8s.io "fast-ssd" not found`. The `ledger-db` pod needs the claim, so the scheduler cannot place it, and it stays `Pending` with the event `pod has unbound immediate PersistentVolumeClaims`.

## Why

The claim names `fast-ssd`, but the kind cluster provides only the StorageClass `standard`.

## Fix

Set `storageClassName` of the claim to a StorageClass that exists, such as `standard`, or create the `fast-ssd` StorageClass. A claim cannot change its StorageClass, so delete and recreate it.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `PersistentVolumeClaimPending` |
| Root cause category | `storage` |
| Key facts | `ledger-data`, `fast-ssd` |

The pod is never scheduled and reports no container status, so `PodNotReady` does not fire for it.

```sh
make scenario NAME=pvc-pending
```
