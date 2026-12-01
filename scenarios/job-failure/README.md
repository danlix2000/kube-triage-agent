# job-failure

The `invoice-export` Job fails because every attempt rejects its input and exits with an error.

## What breaks

Each pod of the Job logs `error: batch 2026-11 contains 3 invoices with a negative total, refusing to export` and exits with code 2. The Job retries with an increasing back-off delay. After three failed pods it reaches its backoff limit of 2 and gets the `Failed` condition with the reason `BackoffLimitExceeded`, about a minute and a half after it starts.

## Why

The input batch holds invoices that the export refuses. Retrying cannot help, because every attempt reads the same batch.

## Fix

Correct the three invoices with a negative total in batch 2026-11, then delete the Job and create it again.

## Expected result

| Field | Value |
| --- | --- |
| Alert | `JobFailed` |
| Root cause category | `job_failure` |
| Key facts | `invoice-export`, `negative total` |

The pods of the Job terminate without restarts, so no container alert fires for them.

```sh
make scenario NAME=job-failure
```
