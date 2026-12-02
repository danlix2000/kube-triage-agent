## Evaluation results

| Setting | Value |
| --- | --- |
| Started | 2026-12-02 10:36 UTC |
| Scenarios | bad-config, crashloop, dependency-failure, hpa-maxed, imagepull, job-failure, no-endpoints, oomkilled, permission-denied, pvc-pending, readiness-failure, backend-partition, container-kill, memory-stress |
| Runs per scenario and model | 3 |
| Prompt version | v2 |

### By model

| Model | Runs | Category | Root cause | Fallback | Errors | Median time | p90 time | Median tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 42 | 86% (36/42) | 100% (42/42) | 0% (0/42) | 0 | 8.3 s | 12.7 s | 12,282 |

### By scenario

| Scenario | Model | Category | Root cause | Fallback | Errors |
| --- | --- | --- | --- | --- | --- |
| bad-config | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| crashloop | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| dependency-failure | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| hpa-maxed | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| imagepull | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| job-failure | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| no-endpoints | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| oomkilled | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| permission-denied | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| pvc-pending | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 1/3 | 3/3 | 0/3 | 0 |
| readiness-failure | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |
| backend-partition | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 2/3 | 3/3 | 0/3 | 0 |
| container-kill | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 0/3 | 3/3 | 0/3 | 0 |
| memory-stress | bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 | 3/3 | 3/3 | 0/3 | 0 |

Category, root cause, and fallback count the scored runs. Errors are runs that could not be scored, and the other columns leave them out. Times, tokens, and costs are per investigation.
