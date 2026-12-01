# hpa-maxed

The `search-indexer` HorizontalPodAutoscaler runs at its maximum of 2 replicas and still cannot bring CPU usage down to its target.

## What breaks

Each `search-indexer` pod uses all the CPU that its limit of 20m allows, which is 200 percent of its request of 10m. The autoscaler targets 50 percent, so it wants more replicas than its maximum of 2. It scales to 2 and stays there with the condition `ScalingLimited` and the reason `TooManyReplicas`. The CPU limit caps the load, so the scenario uses at most 40m of CPU.

## Why

The maximum of 2 replicas is too low for the load at the target utilization of 50 percent.

## Fix

Raise `maxReplicas` of the autoscaler, or reduce the CPU that each pod needs. Raise the CPU request if it does not reflect the real usage.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `HorizontalPodAutoscalerMaxedOut` |
| Root cause category | `scaling_limit` |
| Key facts | `search-indexer`, `max` |

The autoscaler reads CPU usage from the metrics API, so install metrics-server first. It takes about a minute to become ready, and the autoscaler reaches its maximum about a minute after that:

```sh
make metrics-server
make scenario NAME=hpa-maxed
```
