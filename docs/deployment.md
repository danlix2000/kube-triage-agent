# Deployment

The agent runs in Kubernetes as a single pod that the Helm chart in [deploy/helm/kube-triage-agent](../deploy/helm/kube-triage-agent) installs. Alertmanager sends alerts to its Service, and the agent reads the cluster with a read-only service account.

This page covers the local kind cluster and the chart in general. [aws-deployment.md](aws-deployment.md) deploys the agent to Amazon EKS with Amazon Bedrock.

## Local cluster

`make up` creates the kind cluster, installs the monitoring stack, builds the image, loads it into the cluster, and installs the chart, in that order:

```sh
make up
```

The Alertmanager of the monitoring stack already sends alerts labeled `triage: enabled` to `http://kube-triage-agent.kube-triage.svc.cluster.local:8080/webhook/alertmanager`, the Service of the chart. The agent uses Ollama on the host machine, which [Ollama on the host](#ollama-on-the-host) explains. On Linux, start the bridge in a separate terminal once the cluster exists:

```sh
make ollama-bridge
```

Apply a scenario and follow the agent:

```sh
make scenario NAME=crashloop
make logs
```

Alertmanager sends the alert about two minutes after the scenario starts, and the report appears in the logs when the investigation finishes. A local model on a CPU can take ten minutes or more.

| Target | Action |
| --- | --- |
| `make image` | Builds the image `kube-triage-agent:dev`. Set `AGENT_IMAGE` to use another name. |
| `make load` | Copies the image into the nodes of the kind cluster. |
| `make deploy` | Installs or upgrades the chart in the `kube-triage` namespace with [deploy/kind/agent-values.yaml](../deploy/kind/agent-values.yaml). A rebuilt image replaces the running pod. |
| `make logs` | Follows the JSON logs and the console reports of the agent. |
| `make undeploy` | Uninstalls the chart and deletes the `kube-triage` namespace. |
| `make rbac-check` | Proves that the agent cannot read Secrets or change any resource, as [RBAC](#rbac) describes. |
| `make ollama-bridge` | Forwards the kind network to Ollama on a Linux host, in the foreground. |

`make deploy` passes `LLM_MODEL` to the agent when it is set, for example on a slower machine:

```sh
LLM_MODEL=qwen3:4b-instruct make deploy
```

`LLM_PROVIDER` selects another provider. The `fake` provider needs neither a model nor a key and returns a fixed report, which is enough to check the path from Alertmanager to the report:

```sh
LLM_PROVIDER=fake make deploy
```

## Container image

The [Dockerfile](../Dockerfile) builds the virtual environment with uv in a builder stage and copies it onto `python:3.12.16-slim-trixie`. The final image contains no build tools, runs as the numeric user `10001`, compiles its bytecode at build time, and writes only to `/tmp`, so it works with a read-only root filesystem. It includes every LLM provider and carries the standard OCI labels with the version, the git revision, and the build time.

Each release publishes the image for amd64 and arm64 as `ghcr.io/danlix2000/kube-triage-agent`, tagged with the version, as [releasing.md](releasing.md) describes. The chart pulls this image by default. To run your own build in a cluster other than kind, push the image to a registry that the cluster can pull from and set `image.repository` and `image.tag`.

## Helm chart

Each release also publishes the chart to `oci://ghcr.io/danlix2000/charts/kube-triage-agent`, so you can install it without a clone of the repository:

```sh
helm upgrade --install kube-triage-agent oci://ghcr.io/danlix2000/charts/kube-triage-agent \
  --namespace kube-triage \
  --create-namespace
```

All settings come from [values.yaml](../deploy/helm/kube-triage-agent/values.yaml). `config` and `llm` map to the environment variables in [configuration.md](configuration.md), and empty values leave the defaults of the agent in place. The values schema rejects unknown keys, so a value cannot be set under a misspelled or invented name.

| Value | Default | Purpose |
| --- | --- | --- |
| `image.repository`, `image.tag` | `ghcr.io/danlix2000/kube-triage-agent`, the app version | Image of the agent |
| `existingSecret` | empty | Secret with the sensitive settings, as [Secrets](#secrets) describes |
| `config.prometheusUrl` | empty | Prometheus API that the agent queries |
| `config.notifiers` | `console` | Notifiers that receive each report |
| `config.dedupCooldownMinutes`, `config.maxConcurrentInvestigations` | `30`, `2` | Deduplication and concurrency of the webhook server |
| `llm.provider`, `llm.model`, `llm.baseUrl` | `ollama`, provider default, provider default | Model that the agent uses |
| `rbac.readConfigMaps` | `false` | Also allows reading ConfigMaps |
| `serviceMonitor.enabled` | `true` | Creates a ServiceMonitor for the Prometheus Operator |
| `networkPolicy.enabled` | `false` | Creates a NetworkPolicy |
| `resources` | 100m CPU and 256 MiB requested, 1 CPU and 512 MiB limit | Resources of the agent container |

Keep `replicaCount` at 1. The deduplication state lives in the memory of the pod, so a second replica would investigate the same alerts again.

The pod runs as a non-root user with a read-only root filesystem, no capabilities, no privilege escalation, and the `RuntimeDefault` seccomp profile. An `emptyDir` volume at `/tmp` is its only writable path. The liveness probe checks `/healthz` and the readiness probe checks `/readyz`.

### Secrets

The chart never takes sensitive values. Create a Secret in the release namespace, and set `existingSecret` to its name. Every key of the Secret becomes an environment variable of the agent, so the keys are the variable names: `WEBHOOK_TOKEN`, `SLACK_WEBHOOK_URL`, `LLM_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or the standard AWS variables for Bedrock. For example, with the Slack URL in the `SLACK_WEBHOOK_URL` variable of your shell:

```sh
kubectl create namespace kube-triage
kubectl --namespace kube-triage create secret generic kube-triage-agent \
  --from-literal=WEBHOOK_TOKEN="$(openssl rand -hex 32)" \
  --from-literal=SLACK_WEBHOOK_URL="$SLACK_WEBHOOK_URL"
helm upgrade --install kube-triage-agent deploy/helm/kube-triage-agent \
  --namespace kube-triage \
  --set existingSecret=kube-triage-agent \
  --set config.notifiers=console\\,slack
```

With `WEBHOOK_TOKEN` set, configure Alertmanager to send the token, as [server.md](server.md#authentication) shows.

### RBAC

The chart creates a ServiceAccount, a ClusterRole, and a ClusterRoleBinding. The ClusterRole allows only `get`, `list`, and `watch` on pods, pod logs, events, nodes, ReplicaSets, Deployments, StatefulSets, and DaemonSets, in every namespace. It never includes Secrets. `rbac.readConfigMaps=true` adds read access to ConfigMaps.

`make rbac-check` impersonates the service account with `kubectl auth can-i` and fails unless the agent can read everything its tools need and cannot read Secrets or ConfigMaps, create, update, patch, or delete any common resource, exec into or evict pods, impersonate, or escalate. It also lists every rule of the service account and fails on any verb other than `get`, `list`, and `watch`, apart from the self reviews that every authenticated user may create.

### Metrics

With `serviceMonitor.enabled`, the default, the Prometheus Operator scrapes `/metrics` of the agent every 30 seconds. The chart fails when the cluster has no ServiceMonitor resource type. Set `serviceMonitor.enabled=false` on a cluster without the Prometheus Operator. [server.md](server.md#metrics) lists the metrics.

### NetworkPolicy

`networkPolicy.enabled=true` allows traffic to port 8080 only from the peers in `networkPolicy.ingressFrom`, by default the `monitoring` namespace where Alertmanager and Prometheus run. `networkPolicy.egress.enabled=true` also restricts outgoing traffic to the cluster DNS and the rules in `networkPolicy.egress.rules`, which must then allow the Kubernetes API, Prometheus, the model API, and Slack.

## Ollama on the host

With the default `ollama` provider, the agent pod needs a URL at which it reaches Ollama on the host machine. `make deploy` finds it and sets `llm.baseUrl`. To use another URL, set `OLLAMA_URL` for `make deploy`, or set `llm.baseUrl` when you install the chart yourself.

### Docker Desktop

Docker Desktop on macOS, Windows, and Linux resolves `host.docker.internal` to the host, also inside the pods of a kind cluster. `make deploy` detects Docker Desktop and uses `http://host.docker.internal:11434`. Ollama needs no change.

### Linux

With Docker Engine on Linux, the pods reach the host at the gateway address of the `kind` Docker network, for example `172.18.0.1`. `make deploy` reads the address with `docker network inspect kind` and uses `http://<gateway>:11434`. Ollama listens only on `127.0.0.1` by default, so it does not answer on that address, and `make deploy` warns about it. Either option makes it reachable.

Forward the gateway address to Ollama with socat, without a change to Ollama. The bridge runs in the foreground until you press Ctrl+C, and needs the cluster to exist:

```sh
make ollama-bridge
```

The target finds the gateway with `docker network inspect`, checks that socat is installed and prints the install command if it is not, and exits without a bridge when Ollama already answers on the gateway address. Install socat on Debian and Ubuntu with:

```sh
sudo apt install socat
```

Or let Ollama listen on all addresses permanently, through an override of its systemd service:

```sh
sudo systemctl edit ollama
```

Add these lines, save, and restart Ollama:

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
```

```sh
sudo systemctl restart ollama
```

Ollama then also accepts connections from other machines on your network. Block port 11434 for them with a firewall, or use the bridge instead. A firewall can also block the pods, which [troubleshooting.md](troubleshooting.md) covers.
