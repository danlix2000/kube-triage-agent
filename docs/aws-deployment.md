# AWS deployment

This guide deploys the agent to Amazon EKS, where it uses a Claude model on Amazon Bedrock. The local kind cluster in [getting-started.md](getting-started.md) stays the default target and does not depend on anything here.

The deployment creates real AWS resources that cost money for every hour they exist, about USD 0.20 per hour as [Cost](#cost) explains. Run `make aws-down` when you are done.

## Architecture

```mermaid
flowchart LR
    you["Your machine<br/>make, kubectl, helm, docker"]

    subgraph aws["AWS account and region"]
        api["EKS API endpoint<br/>reachable from allowed_cidrs only"]
        ecr["ECR repository<br/>scan on push, last 10 images"]
        bedrock["Amazon Bedrock<br/>Claude through an inference profile"]
        budget["AWS Budgets<br/>optional email alert"]

        subgraph vpc["VPC, two zones"]
            subgraph public["Public subnets"]
                nat["NAT gateway, one for both zones"]
            end
            subgraph private["Private subnets"]
                subgraph nodes["Spot node group, two nodes"]
                    prom["Prometheus and<br/>kube-state-metrics"]
                    am["Alertmanager"]
                    agent["kube-triage-agent"]
                    pia["EKS Pod Identity Agent"]
                    demo["Scenario workloads"]
                end
            end
        end
    end

    you -->|"kubectl, helm"| api
    you -->|"docker push"| ecr
    demo -.->|"pod status"| prom
    prom -->|"firing alerts"| am
    am -->|"webhook"| agent
    agent -->|"get, list, watch"| api
    agent -->|"temporary credentials"| pia
    agent -->|"InvokeModel"| nat
    nat --> bedrock
    nat -->|"image pulls"| ecr
```

The nodes run in private subnets without public addresses and reach AWS services and image registries through the NAT gateway. Every Service is of type `ClusterIP`, so no load balancer is created. You reach Prometheus, Alertmanager, Grafana, and the agent with `kubectl port-forward`.

The agent gets AWS credentials from EKS Pod Identity. Its IAM role allows only `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the configured inference profile and on the model behind it, and only the `kube-triage-agent` service account in the `kube-triage` namespace of this cluster can assume it. No access keys exist anywhere. In Kubernetes, the agent keeps its read-only RBAC role and never reads Secrets.

## What Terraform creates

The configuration in [deploy/aws/terraform](../deploy/aws/terraform) uses the community [VPC](https://registry.terraform.io/modules/terraform-aws-modules/vpc/aws) and [EKS](https://registry.terraform.io/modules/terraform-aws-modules/eks/aws) modules, pinned to exact versions, and creates about 65 resources:

| Component | Configuration |
| --- | --- |
| VPC | Two availability zones, a private `/20` subnet per zone for the nodes, a public `/24` subnet per zone, and one NAT gateway |
| EKS cluster | Kubernetes 1.37, the `STANDARD` support policy, a public API endpoint limited to `allowed_cidrs`, the audit and authenticator logs with 7 days of retention, and Secrets encrypted with a KMS key |
| Add-ons | VPC CNI, kube-proxy, CoreDNS, and the EKS Pod Identity Agent |
| Node group | One managed node group of two Spot nodes with 2 vCPUs and 4 GiB each, six instance types to choose from, encrypted 20 GiB gp3 root volumes, and IMDSv2 only |
| IAM | The role of the agent, its Bedrock policy, and the Pod Identity association with the service account of the agent |
| ECR | The repository `kube-triage-agent` with scan on push, immutable tags, and a lifecycle policy that keeps the last 10 images |
| AWS Budgets | A monthly budget for the whole account that emails `budget_email` when the actual spend exceeds `budget_limit_usd`, created only when `budget_email` is set |

Every resource carries the tags `Project=kube-triage-agent`, `Environment=demo`, `ManagedBy=terraform`, and `Repository=github.com/danlix2000/kube-triage-agent`, plus any tags in the `tags` variable.

### Trade-offs

These choices keep the cost low for a demo cluster. Change them for anything that has to stay up.

- **One NAT gateway.** A NAT gateway per zone would cost about USD 0.05 more per hour. With one gateway, the nodes in the other zone lose outbound access while the zone of the gateway is down, which stops the image pulls and the calls to Bedrock.
- **Spot nodes.** Spot instances cost about a third of on-demand instances, but AWS can reclaim them with two minutes of notice. The node group then starts a replacement. Prometheus keeps its data in an `emptyDir` volume and loses it with the node, and the agent forgets which alerts it has already investigated.
- **Public API endpoint.** The endpoint is public so that you need no VPN, but it answers only the CIDR blocks in `allowed_cidrs`.
- **Control plane logs.** Only the audit and authenticator logs are enabled, for 7 days. The audit log shows that the agent only reads.
- **Kubernetes version.** EKS supports 1.37 in standard support until December 1, 2027, as the [EKS version calendar](https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html) lists. With the `STANDARD` support policy, EKS then upgrades the cluster to the next version instead of moving it to extended support, which costs USD 0.60 instead of USD 0.10 per hour.

## Prerequisites

| Tool | Purpose | Install |
| --- | --- | --- |
| AWS CLI v2 | Credentials, kubeconfig, ECR login | [Install the AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| Terraform 1.10 or later | Creates the AWS resources | [Install Terraform](https://developer.hashicorp.com/terraform/install) |
| kubectl | Talks to the cluster | [Install kubectl](https://kubernetes.io/docs/tasks/tools/) |
| Helm 3.8 or later | Installs the monitoring stack and the agent | [Install Helm](https://helm.sh/docs/intro/install/) |
| Docker | Builds the agent image for `linux/amd64` | [Get Docker](https://docs.docker.com/get-started/get-docker/) |

You also need AWS credentials for an identity that may create the resources above, for example an administrator in a sandbox account. Configure them with `aws configure`, or with `aws sso login` and the `AWS_PROFILE` variable. The identity that runs Terraform becomes the administrator of the cluster, so run `make aws-up` and `make aws-down` with the same identity.

Check everything with:

```sh
make aws-prereqs
```

Each tool shows `found`, followed by your account ID and identity ARN, and the line `All prerequisites of the AWS deployment are met.` A missing tool or invalid credentials stop the check with a message.

### Bedrock model access

By default, the agent calls `us.anthropic.claude-haiku-4-5-20251001-v1:0`, the US inference profile of Claude Haiku 4.5, as [Choose the model](#choose-the-model) explains. The profile routes each request to `us-east-1`, `us-east-2`, or `us-west-2`. Bedrock enables Anthropic models in every account, but two things have to happen once before the agent can call the model.

Claude Haiku 4.5 needs the Anthropic use case form once per account. Open the [Anthropic provider page](https://console.aws.amazon.com/bedrock/home#/providers/anthropic) of the Bedrock console, choose **Submit use case details**, describe your intended use, give a website URL, and choose **Submit form**. Claude Haiku 5.5, Claude Sonnet 5.5, and Claude Opus 5.5 need no form.

The first call of a model in an account subscribes the account to that model through AWS Marketplace, and that call needs the `aws-marketplace:Subscribe`, `aws-marketplace:Unsubscribe`, and `aws-marketplace:ViewSubscriptions` permissions. The role of the agent has none of them on purpose, so make that first call once yourself, for the model that the agent uses:

```sh
aws bedrock-runtime converse \
  --region us-east-1 \
  --model-id us.anthropic.claude-haiku-4-5-20251001-v1:0 \
  --messages '[{"role": "user", "content": [{"text": "Reply with the word OK."}]}]' \
  --query 'output.message.content[?text].text' \
  --output text
```

It prints `OK`. The query keeps only the text blocks of the reply, because a model that thinks adds a reasoning block before its answer. Each model is a separate subscription, so run the command again with the inference profile of every other model that you configure. If it fails with `AccessDeniedException`, work through [the Bedrock access checks](llm-providers.md#accessdeniedexception-model-is-not-available-for-this-account), which cover the use case form, the model agreement, the AWS Marketplace permissions, the AWS Free plan, and a tokens-per-minute quota of zero.

## Configure

Copy the example variables and edit `terraform.tfvars`, which git ignores:

```sh
cp deploy/aws/terraform/terraform.tfvars.example deploy/aws/terraform/terraform.tfvars
```

`allowed_cidrs` is required. It lists the networks that may reach the Kubernetes API, usually only your own public IPv4 address. Find it with:

```sh
curl https://checkip.amazonaws.com
```

If it prints `198.51.100.7`, set `allowed_cidrs = ["198.51.100.7/32"]`. When your address changes, for example on another network, kubectl times out. Update `allowed_cidrs` and run `terraform -chdir=deploy/aws/terraform apply` again. Behind a VPN or a corporate proxy, use the address that the command prints while you are connected.

| Variable | Default | Purpose |
| --- | --- | --- |
| `allowed_cidrs` | required | CIDR blocks that may reach the API endpoint. `0.0.0.0/0` is rejected. |
| `region` | `us-east-1` | Region of every resource and of the Bedrock endpoint |
| `availability_zones` | `["us-east-1a", "us-east-1b"]` | The two zones of the VPC. Change them together with `region`. |
| `name` | `kube-triage` | Name of the cluster and prefix of the other names |
| `kubernetes_version` | `1.37` | A version in EKS standard support |
| `node_instance_types` | `t3.medium`, `t3a.medium`, `c5.large`, `c5a.large`, `c6i.large`, `c6a.large` | Spot instance types, all x86_64 with 2 vCPUs and 4 GiB |
| `node_count` | `2` | Number of nodes |
| `bedrock_model_id` | `anthropic.claude-haiku-4-5-20251001-v1:0` | Model that the agent may invoke |
| `bedrock_inference_profile_id` | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | Inference profile that the agent calls. It must end with `bedrock_model_id`. |
| `budget_email` | empty | Email address of the budget alert. Empty creates no budget. |
| `budget_limit_usd` | `50` | Monthly spend of the account above which the alert is sent |
| `ecr_repository_name` | `kube-triage-agent` | Name of the ECR repository |
| `vpc_cidr` | `10.40.0.0/16` | CIDR block of the VPC |
| `environment`, `tags` | `demo`, none | Tags on every resource |

### Choose the model

The agent needs a model that calls tools and returns its report as a JSON object. These Claude models support client-side tool calling, structured output, and the Converse API on Bedrock, according to their model cards, and none of them can be called with the bare model ID in `us-east-1`, so the agent always calls an inference profile:

| Model | `bedrock_model_id` | `bedrock_inference_profile_id` | Input and output price per million tokens | Use |
| --- | --- | --- | --- | --- |
| [Claude Haiku 4.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-4-5.html), the default | `anthropic.claude-haiku-4-5-20251001-v1:0` | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | about USD 1.10 and 5.50 | Low cost and latency, and usually a tokens-per-minute quota above zero on new accounts. Needs the use case form. |
| [Claude Haiku 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) | `anthropic.claude-haiku-5-5` | `us.anthropic.claude-haiku-5-5` | about USD 0.11 and 0.55 | The lowest price, once the account has a quota for it |
| [Claude Sonnet 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-5.html) | `anthropic.claude-sonnet-5-5` | `us.anthropic.claude-sonnet-5-5` | about USD 2.20 and 11 | Stronger reasoning. It always thinks before it answers, which adds output tokens. It accepts only the `auto` and `none` tool choices, and the agent uses `auto`. |
| [Claude Opus 5.5](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-opus-5-5.html) | `anthropic.claude-opus-5-5` | `us.anthropic.claude-opus-5-5` | about USD 4.40 and 22 | The highest quality, for incidents with ambiguous or conflicting evidence |

Claude Haiku 4.5 is the default, because the newest Claude models often have a tokens-per-minute quota of zero on new AWS accounts, which blocks every call. Before you switch to a newer model, check its quota as [The tokens-per-minute quota is zero](llm-providers.md#the-tokens-per-minute-quota-is-zero) shows. Claude Haiku 4.5 is an older model, so check its lifecycle status on its model card from time to time.

The prices are list prices, plus about 10 percent for the US inference profile. Third-party sources report those of the 5.5 models, so confirm all of them on the [Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/). Claude Haiku 5.5 charges a higher rate for prompts above 100,000 tokens, which the agent never reaches, because it limits the conversation to 40,000 characters.

To use Claude Opus 5.5 instead, add both lines to `terraform.tfvars`:

```hcl
bedrock_model_id             = "anthropic.claude-opus-5-5"
bedrock_inference_profile_id = "us.anthropic.claude-opus-5-5"
```

Then make the first call of [Bedrock model access](#bedrock-model-access) with `--model-id us.anthropic.claude-opus-5-5`, and run `make aws-up`. Terraform changes the IAM policy of the agent in place, and Helm restarts the agent with the new model. `make aws-up` always passes the region and the profile from Terraform to the agent, so the IAM policy and the agent name the same model.

For another model or region, use a model and an inference profile that the Bedrock model card lists for the region. The prefix of the profile must match the region: `us.` for a US region such as the default `us-east-1`, `eu.` for an EU region, and so on, as [llm-providers.md](llm-providers.md#bedrock-inference-profiles) explains. Check that the profile exists:

```sh
aws bedrock list-inference-profiles --region us-east-1 \
  --query 'inferenceProfileSummaries[].inferenceProfileId' --output text
```

## Deploy

```sh
make aws-up
```

`make aws-up` runs these stages in order. The whole run takes about 20 to 30 minutes.

1. **Prerequisites.** The same output as `make aws-prereqs`.
2. **Terraform init.** Terraform downloads the AWS provider and the VPC, EKS, and KMS modules and prints `Terraform has been successfully initialized!`.
3. **Terraform apply.** Terraform prints the plan, ending with a line such as `Plan: 65 to add, 0 to change, 0 to destroy.`, one more with a budget, and asks `Do you want to perform these actions?`. Type `yes`. The cluster takes about 10 minutes, the node group and the add-ons about 5 more. Terraform ends with `Apply complete!` and the outputs `agent_role_arn`, `bedrock_model`, `cluster_name`, `ecr_repository_url`, `kubernetes_version`, `region`, and `update_kubeconfig_command`.
4. **Kubeconfig.** `Added new context kube-triage-aws to` your kubeconfig file, then both nodes with `STATUS` `Ready`, their instance types, and the capacity type `SPOT`.
5. **Image.** `Login Succeeded` from the ECR login, the Docker build for `linux/amd64`, and the push of a new tag made of the version, the git revision, and the UTC time of the build. The first build on a machine with another architecture, such as an Apple silicon Mac, takes a few minutes longer.
6. **Monitoring.** The kube-prometheus-stack installation, `Applying the demo alert rules.`, and the pods of the `monitoring` namespace, all `Running`. This takes 3 to 5 minutes.
7. **Agent.** The chart installation with [values-aws.yaml](../deploy/helm/kube-triage-agent/values-aws.yaml), the agent pod `Running` with `READY` `1/1`, and `The agent receives AWS credentials from EKS Pod Identity.`

When a stage fails, fix the cause and run `make aws-up` again. Terraform and Helm only apply what is missing.

Check the deployment:

```sh
kubectl --context kube-triage-aws get nodes --label-columns eks.amazonaws.com/capacityType
kubectl --context kube-triage-aws --namespace kube-triage get pods
aws eks list-pod-identity-associations --region us-east-1 --cluster-name kube-triage
kubectl --context kube-triage-aws auth can-i get secrets --all-namespaces \
  --as system:serviceaccount:kube-triage:kube-triage-agent
```

The last command prints `no`, because the agent cannot read Secrets.

## Run the scenarios

The scenarios in [scenarios](../scenarios) work on EKS unchanged. Create the `demo` namespace once, apply a scenario, and follow the agent in a second terminal:

```sh
kubectl --context kube-triage-aws create namespace demo
kubectl --context kube-triage-aws apply -f scenarios/crashloop/manifest.yaml
kubectl --context kube-triage-aws --namespace kube-triage logs --follow deployment/kube-triage-agent
```

About two minutes after the scenario starts, Alertmanager sends `ContainerCrashLooping` to the agent, and the log shows `Alert queued for investigation` and `Investigation started`. With Bedrock, the investigation usually takes less than two minutes. The log then shows `Investigation completed` with `"generated_by": "llm"`, followed by the report with the root cause category `missing_config`.

`make scenarios` lists every scenario with its expected alert. Apply another one with its manifest, for example `scenarios/oomkilled/manifest.yaml`. The agent investigates each alert once within the deduplication cooldown of 30 minutes. Remove all scenarios with:

```sh
kubectl --context kube-triage-aws delete namespace demo
```

Open the user interfaces through port forwards, each in its own terminal:

```sh
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-prometheus 9090:9090
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-alertmanager 9093:9093
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-grafana 3000:80
```

Prometheus is then at http://localhost:9090, Alertmanager at http://localhost:9093, and Grafana at http://localhost:3000 with the user `admin` and the password from:

```sh
kubectl --context kube-triage-aws --namespace monitoring get secret kube-prometheus-stack-grafana \
  --output go-template='{{index .data "admin-password" | base64decode}}'
```

## Cost

The estimate is for `us-east-1` with the defaults. Prices change, and Spot prices change every hour, so confirm them on the [EKS](https://aws.amazon.com/eks/pricing/), [VPC](https://aws.amazon.com/vpc/pricing/), [EC2 Spot](https://aws.amazon.com/ec2/spot/pricing/), [EBS](https://aws.amazon.com/ebs/pricing/), and [Bedrock](https://aws.amazon.com/bedrock/pricing/) pricing pages.

| Item | Price | USD per hour |
| --- | --- | --- |
| EKS control plane in standard support | USD 0.10 per hour | 0.100 |
| NAT gateway | USD 0.045 per hour, plus USD 0.045 per GB processed | 0.045 |
| Public IPv4 address of the NAT gateway | USD 0.005 per hour | 0.005 |
| Two Spot nodes with 2 vCPUs and 4 GiB | about USD 0.0125 to 0.028 per node and hour, against USD 0.0416 on demand for `t3.medium` | 0.025 to 0.056 |
| Two 20 GiB gp3 volumes | USD 0.08 per GB and month | 0.004 |
| KMS key of the cluster | USD 1 per month | 0.001 |
| CloudWatch Logs for the audit log | USD 0.50 per GB ingested | about 0.01 |
| ECR storage | USD 0.10 per GB and month, about 0.2 GB per image | below 0.001 |
| AWS Budgets | free without budget actions | 0 |
| **Total without Bedrock** | | **about 0.19 to 0.22** |

That is about USD 5 per day or USD 150 per month if the cluster keeps running. The first deployment also pulls 1 to 2 GB of images through the NAT gateway, which costs less than USD 0.10.

Bedrock charges per token, at the prices in [Choose the model](#choose-the-model). With the default limits of 5 iterations and 40,000 characters of conversation, an investigation reads at most about 85,000 input tokens and usually far fewer. The output depends on how much the model thinks. One investigation costs about USD 0.03 to 0.12 with Claude Haiku 4.5, about USD 0.01 with Claude Haiku 5.5, about USD 0.05 to 0.40 with Claude Sonnet 5.5, and about USD 0.10 to 0.60 with Claude Opus 5.5. Running all five scenarios once in a two hour session with the default model costs about USD 0.40 for the infrastructure and about USD 0.25 for Bedrock.

## Teardown

```sh
make aws-down
```

`make aws-down` checks the tools and the credentials, uninstalls every Helm release in the cluster, and deletes the `demo` namespace, so that nothing that Kubernetes created in AWS blocks the deletion of the VPC. It then runs `terraform destroy`, which prints a plan that destroys every resource and asks for `yes`. The destruction takes about 10 to 15 minutes and ends with `Destroy complete!`. The script then removes the `kube-triage-aws` context from your kubeconfig and reminds you to check the billing console.

AWS reports costs with a delay of up to a day. Check the [Billing and Cost Management console](https://console.aws.amazon.com/costmanagement/home) the next day. To list anything that still carries the project tag:

```sh
aws resourcegroupstaggingapi get-resources --region us-east-1 \
  --tag-filters Key=Project,Values=kube-triage-agent \
  --query 'ResourceTagMappingList[].ResourceARN'
```

It prints an empty list, apart from the KMS key, which stays in the `PendingDeletion` state for 7 days before AWS deletes it. Deleted resources can appear in this list for a short while.

If the cluster is unreachable, for example because your IP address changed, `make aws-down` skips the Kubernetes cleanup and still destroys everything with Terraform.

## Remote state

Terraform keeps its state in `deploy/aws/terraform/terraform.tfstate` on your machine, which git ignores. Keep that file until `make aws-down` has finished, because Terraform cannot destroy resources without it. To share the state or keep it safe, store it in S3 instead. Create a versioned bucket once:

```sh
BUCKET="kube-triage-tfstate-$(aws sts get-caller-identity --query Account --output text)"
aws s3api create-bucket --bucket "$BUCKET" --region us-east-1
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
```

Outside `us-east-1`, add `--create-bucket-configuration LocationConstraint=<region>` to `create-bucket`. Then add a backend configuration and move the state into the bucket:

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

## Troubleshooting

- **`UnsupportedAvailabilityZoneException` during apply.** EKS does not support one of the zones in your account. Set two other zones in `availability_zones` and run `make aws-up` again.
- **kubectl times out or reports `i/o timeout`.** Your public IP address is no longer in `allowed_cidrs`. Update it and run `terraform -chdir=deploy/aws/terraform apply`.
- **The node group stays in `CREATE_IN_PROGRESS` and then fails.** Spot capacity for the instance types is short. Add more types with 2 vCPUs and 4 GiB to `node_instance_types`, or choose other zones.
- **The agent logs `AccessDeniedException` from Bedrock.** Make the first call of [Bedrock model access](#bedrock-model-access) with your own identity. If that fails too, for example with `is not available for this account`, work through [the Bedrock access checks](llm-providers.md#accessdeniedexception-model-is-not-available-for-this-account).
- **The agent logs `ValidationException` with `on-demand throughput isn't supported`.** The agent calls the model ID instead of an inference profile. Set `bedrock_inference_profile_id` and run `make aws-up` again.
- **`make aws-up` warns that the agent pod has no EKS Pod Identity credentials.** The Pod Identity association was created after the pod started. Restart the pod with `kubectl --context kube-triage-aws --namespace kube-triage rollout restart deployment/kube-triage-agent`.
