# oomkilled

The `report-generator` Deployment allocates more memory than its container limit allows.

## What breaks

The container logs `loading report dataset into memory` and keeps allocating memory until it reaches its 24Mi limit. The kernel kills it, the container status shows the termination reason `OOMKilled` with exit code 137, and the kubelet restarts it. Every restart ends the same way.

## Why

The memory limit of 24Mi is lower than the memory the workload needs.

## Fix

Raise the memory limit to cover the workload, or reduce the memory the workload uses.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `ContainerOOMKilled` |
| Root cause category | `oom` |
| Key facts | `24Mi` |

The repeated restarts also put the container into `CrashLoopBackOff`, so `ContainerCrashLooping` fires for the same pod. Its root cause is the same.

```sh
make scenario NAME=oomkilled
```
