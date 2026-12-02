## Evaluation results

| Setting | Value |
| --- | --- |
| Started | 2026-12-02 07:31 UTC |
| Scenarios | bad-config, crashloop, dependency-failure, hpa-maxed, imagepull, job-failure, no-endpoints, oomkilled, permission-denied, pvc-pending, readiness-failure, backend-partition, container-kill, memory-stress |
| Runs per scenario and model | 1 |
| Prompt version | v2 |

### By model

| Model | Runs | Category | Root cause | Fallback | Errors | Median time | p90 time | Median tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ollama:qwen3:4b-instruct | 14 | 57% (8/14) | 71% (10/14) | 0% (0/14) | 0 | 757.5 s | 996.5 s | 13,984 |

### By scenario

| Scenario | Model | Category | Root cause | Fallback | Errors |
| --- | --- | --- | --- | --- | --- |
| bad-config | ollama:qwen3:4b-instruct | 0/1 | 1/1 | 0/1 | 0 |
| crashloop | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| dependency-failure | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| hpa-maxed | ollama:qwen3:4b-instruct | 0/1 | 0/1 | 0/1 | 0 |
| imagepull | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| job-failure | ollama:qwen3:4b-instruct | 0/1 | 1/1 | 0/1 | 0 |
| no-endpoints | ollama:qwen3:4b-instruct | 1/1 | 0/1 | 0/1 | 0 |
| oomkilled | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| permission-denied | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| pvc-pending | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| readiness-failure | ollama:qwen3:4b-instruct | 1/1 | 1/1 | 0/1 | 0 |
| backend-partition | ollama:qwen3:4b-instruct | 0/1 | 1/1 | 0/1 | 0 |
| container-kill | ollama:qwen3:4b-instruct | 0/1 | 0/1 | 0/1 | 0 |
| memory-stress | ollama:qwen3:4b-instruct | 0/1 | 0/1 | 0/1 | 0 |

Category, root cause, and fallback count the scored runs. Errors are runs that could not be scored, and the other columns leave them out. Times, tokens, and costs are per investigation.
