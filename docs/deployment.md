# Deployment reference

This page describes the container image, the Helm chart, and the AWS infrastructure in detail. The path guides use them with working defaults, so read this page when you change those defaults. [By path](#by-path) shows how each path installs the chart and sets the webhook token.

## By path

### Path A: the kind cluster

In [Path A](path-a-kind-ollama.md), `make image` builds the image, `make load` copies it into the kind nodes, and `make deploy` installs the chart from the repository with [deploy/kind/agent-values.yaml](../deploy/kind/agent-values.yaml). `make deploy` passes `LLM_PROVIDER`, `LLM_MODEL`, the time limits, and the Ollama URL to the chart. Change any other value with `helm upgrade --reuse-values`, as [configuration.md](configuration.md#path-a) shows. `make deploy` resets those changes.

To require the [webhook token](#webhook-token), save the values file of that section as `webhook-token-values.yaml`, then store the token for the agent and for Alertmanager, apply the values to the monitoring stack, and reference the Secret from the agent:

```sh
TOKEN=$(openssl rand -hex 32)
kubectl --context kind-kube-triage --namespace kube-triage create secret generic kube-triage-agent \
  --from-literal=WEBHOOK_TOKEN="$TOKEN"
kubectl --context kind-kube-triage --namespace monitoring create secret generic kube-triage-webhook \
  --from-literal=token="$TOKEN"
MONITORING_VALUES=webhook-token-values.yaml make monitoring
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent --kube-context kind-kube-triage \
  --namespace kube-triage --reuse-values --set-string existingSecret=kube-triage-agent --wait
```

`make monitoring` without `MONITORING_VALUES` removes the token from Alertmanager again, and `make deploy` removes `existingSecret` from the agent.

### Path B: the server on your machine

In [Path B](path-b-kind-bedrock.md), the agent runs on your machine with `make run` or `kube-triage investigate`, so the image and the Helm chart do not apply. To require the webhook token, export it before you start the server. `make send-test-alert` reads `WEBHOOK_TOKEN` from the environment or from `.env` and sends it:

```sh
export WEBHOOK_TOKEN=$(openssl rand -hex 32)
make run
```

### Path C: the EKS cluster

In [Path C](path-c-eks-bedrock.md), `make aws-up` builds the image for `linux/amd64`, pushes it to the ECR repository that Terraform created, and installs the chart from the repository with [values-aws.yaml](../deploy/helm/kube-triage-agent/values-aws.yaml) and the region and the model from Terraform. [AWS infrastructure](#aws-infrastructure) describes what Terraform creates.

To require the webhook token, save the values file of [Webhook token](#webhook-token) as `webhook-token-values.yaml`, store the token, and upgrade both releases. `make aws-up` installs the monitoring stack without that file, so the upgrade reads the chart version that runs and keeps the other values:

```sh
TOKEN=$(openssl rand -hex 32)
kubectl --context kube-triage-aws --namespace kube-triage create secret generic kube-triage-agent \
  --from-literal=WEBHOOK_TOKEN="$TOKEN"
kubectl --context kube-triage-aws --namespace monitoring create secret generic kube-triage-webhook \
  --from-literal=token="$TOKEN"
KPS_VERSION=$(helm get metadata kube-prometheus-stack --kube-context kube-triage-aws --namespace monitoring | sed -n 's/^VERSION: //p')
helm upgrade kube-prometheus-stack oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --kube-context kube-triage-aws --namespace monitoring --version "$KPS_VERSION" \
  --reuse-values --values webhook-token-values.yaml --wait
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent --kube-context kube-triage-aws \
  --namespace kube-triage --reuse-values --set-string existingSecret=kube-triage-agent --wait
```

`make aws-up` resets both releases, so run the two `helm upgrade` commands again after it.

### Path D: an existing cluster

In [Path D](existing-cluster.md), you install the chart with your own values file, the published image or one from your registry, and the optional PrometheusRule and AlertmanagerConfig of the chart. To require the webhook token, store it for the agent and, in the namespace of the AlertmanagerConfig, for Alertmanager:

```sh
TOKEN=$(openssl rand -hex 32)
kubectl --namespace kube-triage create secret generic kube-triage-agent \
  --from-literal=WEBHOOK_TOKEN="$TOKEN"
kubectl --namespace monitoring create secret generic kube-triage-webhook \
  --from-literal=token="$TOKEN"
```

Then reference both Secrets in `my-values.yaml`:

```yaml
existingSecret: kube-triage-agent
alertmanagerConfig:
  bearerTokenSecret:
    name: kube-triage-webhook
```

Run the install command of [Path D](existing-cluster.md#install) again. The AlertmanagerConfig then sends the token, so the values file of [Webhook token](#webhook-token) is not needed. With a plain Alertmanager, add the `http_config` of that section to the receiver of [Other Prometheus setups](existing-cluster.md#other-prometheus-setups).

If the `kube-triage-agent` Secret already holds `SLACK_WEBHOOK_URL` or `ANTHROPIC_API_KEY`, on any path, create it with all keys and pipe it through `--dry-run=client --output yaml | kubectl replace -f -`, as [notifications.md](notifications.md#path-d-the-agent-in-an-existing-cluster) shows.

## Container image

The [Dockerfile](../Dockerfile) builds the virtual environment with uv in a builder stage and copies it onto `python:3.12.16-slim-trixie`. The final image contains no build tools and no kubectl, runs as the numeric user `10001`, compiles its bytecode at build time, and writes only to `/tmp`, so it works with a read-only root filesystem. It includes every LLM provider and carries the standard OCI labels with the version, the git revision, and the build time.

Each release publishes the image for amd64 and arm64 as `ghcr.io/danlix2000/kube-triage-agent`, tagged with the version, as [Cutting a release](development.md#cutting-a-release) describes. The chart pulls this image by default. To run your own build in a cluster other than kind, build it with `make image`, push it to a registry that the cluster can pull from, and set `image.repository` and `image.tag`. `AGENT_IMAGE` sets the name that `make image` builds.

## Helm chart

The chart in [deploy/helm/kube-triage-agent](../deploy/helm/kube-triage-agent) installs the agent as a single pod with a Service, a read-only service account, and a ServiceMonitor. Each release publishes it to `oci://ghcr.io/danlix2000/charts/kube-triage-agent`, so it installs without a clone of the repository:

```sh
helm upgrade --install kube-triage-agent oci://ghcr.io/danlix2000/charts/kube-triage-agent \
  --namespace kube-triage \
  --create-namespace \
  --set config.prometheusUrl=http://kube-prometheus-stack-prometheus.monitoring.svc:9090
```

Point the webhook receiver of your Alertmanager at `http://kube-triage-agent.kube-triage.svc:8080/webhook/alertmanager`, and add the label `triage: enabled` to the alert rules that the agent should investigate. With the Prometheus Operator, the chart can create the rules and the route itself. [Path D](existing-cluster.md) describes the installation into an existing cluster.

All settings come from [values.yaml](../deploy/helm/kube-triage-agent/values.yaml). `config` and `llm` map to the environment variables in [configuration.md](configuration.md), and empty values leave the defaults of the agent in place. The values schema rejects unknown keys, so a value cannot be set under a misspelled name, and it rejects keys for sensitive values.

| Value | Default | Purpose |
| --- | --- | --- |
| `image.repository`, `image.tag` | `ghcr.io/danlix2000/kube-triage-agent`, the app version | Image of the agent |
| `existingSecret` | empty | Secret with the sensitive settings, as [Secrets](#secrets) describes |
| `config.prometheusUrl` | empty | Prometheus API that the agent queries. Empty skips the metrics. |
| `config.notifiers` | `console` | Notifiers that receive each report |
| `config.dedupCooldownMinutes`, `config.maxConcurrentInvestigations` | `30`, `2` | Deduplication and concurrency of the webhook server |
| `config.agentMaxIterations`, `config.agentTimeoutSeconds`, `llm.timeoutSeconds` | `5`, then empty for the default of the provider: 900 seconds for Ollama and 300 for hosted providers | Limits of the investigation loop and of each model request |
| `llm.provider`, `llm.model`, `llm.baseUrl`, `llm.region` | `ollama`, then the provider defaults | Model that the agent uses |
| `rbac.readConfigMaps` | `false` | Also allows reading ConfigMaps |
| `serviceMonitor.enabled`, `serviceMonitor.labels` | `true`, none | Creates a ServiceMonitor for the Prometheus Operator, with the labels that the Prometheus selects |
| `prometheusRule.enabled`, `prometheusRule.labels`, `prometheusRule.namespaceMatcher`, `prometheusRule.for` | `false`, none, `namespace!~"kube-system"`, from 2 to 15 minutes | Creates a PrometheusRule with the triage alert rules, as [Path D](existing-cluster.md#production-tuning) describes |
| `alertmanagerConfig.enabled`, `alertmanagerConfig.namespace`, `alertmanagerConfig.matchers` | `false`, the release namespace, `triage=enabled` | Creates an AlertmanagerConfig that routes alerts to the agent, as [Path D](existing-cluster.md#kube-prometheus-stack) describes |
| `networkPolicy.enabled` | `false` | Creates a NetworkPolicy |
| `resources` | 100m CPU and 256 MiB requested, 1 CPU and 512 MiB limit | Resources of the agent container |

Keep `replicaCount` at 1. The deduplication state lives in the memory of the pod, so a second replica would investigate the same alerts again. A rolling update can run two pods for a short time, each with its own state.

The pod runs as a non-root user with a read-only root filesystem, no capabilities, no privilege escalation, and the `RuntimeDefault` seccomp profile. An `emptyDir` volume at `/tmp` is its only writable path. The liveness probe checks `/healthz` and the readiness probe checks `/readyz`.

### Secrets

The chart never takes sensitive values. Create a Secret in the release namespace and set `existingSecret` to its name. Every key of the Secret becomes an environment variable of the agent, so the keys are the variable names: `WEBHOOK_TOKEN`, `SLACK_WEBHOOK_URL`, `LLM_API_KEY`, `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY`. The kubelet injects them when the pod starts, so the agent itself never reads Secrets through the API, and a changed Secret takes effect after `kubectl rollout restart deployment/kube-triage-agent`. [notifications.md](notifications.md) shows the Slack example for each path.

On EKS, the agent receives AWS credentials from EKS Pod Identity and needs no AWS keys in the Secret.

### Webhook token

When `WEBHOOK_TOKEN` is set, the webhook requires the header `Authorization: Bearer <token>`. The same token goes into the Secret of the agent and into a Secret named `kube-triage-webhook` with the key `token`, which Alertmanager mounts and sends. [By path](#by-path) shows the commands of each path.

With the kube-prometheus-stack of Paths A and C, add the values below to the monitoring stack. Helm replaces lists instead of merging them, so the file repeats both receivers of [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml):

```yaml
alertmanager:
  alertmanagerSpec:
    secrets:
      - kube-triage-webhook
  config:
    receivers:
      - name: "null"
      - name: triage-agent
        webhook_configs:
          - url: http://kube-triage-agent.kube-triage.svc.cluster.local:8080/webhook/alertmanager
            send_resolved: true
            http_config:
              authorization:
                type: Bearer
                credentials_file: /etc/alertmanager/secrets/kube-triage-webhook/token
```

The probes and the metrics endpoint need no token.

### RBAC

The chart creates a ServiceAccount, a ClusterRole, and a ClusterRoleBinding. The ClusterRole allows only `get`, `list`, and `watch`, in every namespace, on the resources that the evidence tools read:

| API group | Resources | Read by |
| --- | --- | --- |
| core | `pods`, `pods/log`, `events` | The pod status, logs, and events, the failed pods of a Job, and the events of a namespace, a node, a claim, or a Job |
| core | `nodes` | The node conditions |
| core | `persistentvolumeclaims` | The PersistentVolumeClaim status |
| core | `services` | The selector and ports of a Service |
| `apps` | `replicasets`, `deployments`, `statefulsets`, `daemonsets` | The owner workload and the rollout history |
| `batch` | `jobs`, `cronjobs` | The Job and CronJob status |
| `autoscaling` | `horizontalpodautoscalers` | The autoscaler status |
| `discovery.k8s.io` | `endpointslices` | The ready and not ready endpoints of a Service |
| `storage.k8s.io` | `storageclasses` | The StorageClass of a claim |

It never includes Secrets. `rbac.readConfigMaps=true` adds read access to ConfigMaps, which the built-in tools do not need.

With `rbac.create=false`, the chart creates neither the ClusterRole nor the binding, and a role that you manage must grant the service account the same rules. A tool whose resource the role does not grant returns a `forbidden` error result, and the investigation continues with the rest of the evidence.

`make rbac-check` works on the kind cluster of this repository. It impersonates the service account with `kubectl auth can-i` and fails unless the agent can read every resource in the table above and cannot read Secrets or ConfigMaps, create, update, patch, or delete any of these or any other common resource, exec into or evict pods, impersonate, or escalate. It also lists every rule of the service account and fails on any verb other than `get`, `list`, and `watch`, apart from the self reviews that every authenticated user may create. A chart test checks that the ClusterRole grants exactly these resources and that `make rbac-check` covers each of them. On another cluster, run the `kubectl auth can-i` commands of [Path C](path-c-eks-bedrock.md#verify) or [Path D](existing-cluster.md#verify).

The binding covers every namespace, because an alert can come from any of them. [security.md](security.md#namespace-scope) explains what this means for a cluster with several tenants.

### Metrics

With `serviceMonitor.enabled`, the default, the Prometheus Operator scrapes `/metrics` of the agent every 30 seconds. The chart fails when the cluster has no ServiceMonitor resource type, so set `serviceMonitor.enabled=false` on a cluster without the Prometheus Operator. [architecture.md](architecture.md#logging-and-metrics) lists the metrics.

### NetworkPolicy

`networkPolicy.enabled=true` allows traffic to port 8080 only from the peers in `networkPolicy.ingressFrom`, by default the `monitoring` namespace where Alertmanager and Prometheus run. `networkPolicy.egress.enabled=true` also restricts outgoing traffic to the cluster DNS and the rules in `networkPolicy.egress.rules`, which must then allow the Kubernetes API, Prometheus, the model API, and Slack.

A NetworkPolicy has an effect only when the network plugin of the cluster enforces it. On Amazon EKS, the VPC CNI add-on enforces NetworkPolicies only when its network policy support is enabled, as the [EKS documentation](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy-configure.html) describes. The Terraform configuration of Path C does not enable it.

## AWS infrastructure

The Terraform configuration in [deploy/aws/terraform](../deploy/aws/terraform), which [Path C](path-c-eks-bedrock.md) applies, uses the community [VPC](https://registry.terraform.io/modules/terraform-aws-modules/vpc/aws) and [EKS](https://registry.terraform.io/modules/terraform-aws-modules/eks/aws) modules, pinned to exact versions, and creates about 65 resources:

| Component | Configuration |
| --- | --- |
| VPC | Two availability zones, a private `/20` subnet per zone for the nodes, a public `/24` subnet per zone, and one NAT gateway |
| EKS cluster | Kubernetes 1.37, the `STANDARD` support policy, a public API endpoint limited to `allowed_cidrs`, the audit and authenticator logs with 7 days of retention, and Secrets encrypted with a KMS key |
| Add-ons | VPC CNI, kube-proxy, CoreDNS, and the EKS Pod Identity Agent |
| Node group | One managed node group of two Spot nodes with 2 vCPUs and 4 GiB each, six instance types to choose from, encrypted 20 GiB gp3 root volumes, and IMDSv2 only |
| IAM | The role of the agent, its Bedrock policy, and the Pod Identity association with the service account of the agent |
| ECR | The repository `kube-triage-agent` with scan on push, immutable tags, and a lifecycle policy that keeps the last 10 images |
| AWS Budgets | A monthly budget for the whole account that emails `budget_email` when the actual spend exceeds `budget_limit_usd`, created only when `budget_email` is set |

Every resource carries the tags `Project=kube-triage-agent`, `Environment=demo`, `ManagedBy=terraform`, and `Repository=github.com/danlix2000/kube-triage-agent`, plus any tags in the `tags` variable. The nodes run in private subnets without public addresses, every Service is of type `ClusterIP`, and no load balancer is created.

### Trade-offs

These choices keep the cost low for a demo cluster. Change them for a cluster that has to stay up.

- **One NAT gateway.** A NAT gateway per zone would add the charge of a second gateway. With one gateway, the nodes in the other zone lose outbound access while the zone of the gateway is down, which stops image pulls and calls to Bedrock.
- **Spot nodes.** Spot instances cost less than on-demand instances, but AWS can reclaim them with two minutes of notice. The node group then starts a replacement. Prometheus keeps its data in an `emptyDir` volume and loses it with the node, and the agent forgets which alerts it has already investigated.
- **Public API endpoint.** The endpoint is public so that you need no VPN, but it answers only the CIDR blocks in `allowed_cidrs`.
- **Control plane logs.** Only the audit and authenticator logs are enabled, for 7 days. The audit log shows that the agent only reads.
- **Kubernetes version.** The [EKS version calendar](https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html) lists when the standard support of version 1.37 ends. With the `STANDARD` support policy, EKS then upgrades the cluster to the next version instead of moving it to extended support, which costs more.

### Terraform state in Amazon S3

Terraform keeps its state in `deploy/aws/terraform/terraform.tfstate` on your machine. The state records the account ID and the settings of every resource, so do not commit or share it. Git ignores the state files.

To share the state with your team or to keep it safe, store it in S3. Create a versioned bucket once. New buckets block public access and encrypt their objects by default:

```sh
BUCKET="kube-triage-tfstate-$(aws sts get-caller-identity --query Account --output text)"
aws s3api create-bucket --bucket "$BUCKET" --region us-east-1
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
```

Outside `us-east-1`, add `--create-bucket-configuration LocationConstraint=YOUR_REGION` to `create-bucket`, with your region in place of `YOUR_REGION`. Then add a backend configuration and move the state into the bucket:

```sh
cat > deploy/aws/terraform/backend.tf <<EOF
terraform {
  backend "s3" {
    bucket       = "${BUCKET}"
    key          = "kube-triage-agent/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}
EOF
terraform -chdir=deploy/aws/terraform init -migrate-state
```

Terraform asks whether to copy the existing state to the new backend. Answer `yes`. `use_lockfile` locks the state with a lock file in the bucket, so no DynamoDB table is needed. Delete the bucket only after `make aws-down` has finished.

The file `backend.tf` contains the name of the bucket and therefore your account ID, and git does not ignore it. Exclude it in your clone before you commit other changes:

```sh
echo 'deploy/aws/terraform/backend.tf' >> .git/info/exclude
```
