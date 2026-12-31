# Path C: Amazon EKS with Amazon Bedrock

This guide deploys the agent to Amazon EKS, where it uses Claude on Amazon Bedrock. Terraform creates the cluster, and a single command deploys the monitoring stack and the agent. The agent receives temporary AWS credentials from EKS Pod Identity, so no AWS access keys are stored in the cluster.

The deployment creates [billable AWS resources](#billable-resources). Run `make aws-down` when you no longer need them.

Values that you must replace are written in capitals, such as `YOUR_PUBLIC_IP`. The text next to each one explains how to find it.

## What you get

- An EKS cluster with Kubernetes 1.37 and two Spot nodes in private subnets, created by the Terraform configuration in [deploy/aws/terraform](../deploy/aws/terraform).
- The kube-prometheus-stack and the demo alert rules, as in the local paths.
- The agent, calling Claude Haiku 4.5 on Bedrock through the US inference profile. Its IAM role may invoke only that one model, and only the service account of the agent can assume it.
- The full automatic flow: a demo scenario breaks a workload, Prometheus detects it, Alertmanager sends the alert, and the agent writes its report to its log within about two minutes. [notifications.md](notifications.md#path-c-the-agent-on-eks) adds Slack.
- No public load balancer. You reach Prometheus, Alertmanager, and Grafana through `kubectl port-forward`, and the public endpoint of the Kubernetes API accepts only the networks in `allowed_cidrs`.

![Amazon EKS and Amazon Bedrock deployment: Terraform creates a VPC with private nodes, an EKS cluster, an ECR repository, and an IAM role, the agent receives temporary credentials through EKS Pod Identity and calls one Bedrock model through a NAT gateway](images/aws-deployment.png)

**Shared guides:** [prerequisites.md](prerequisites.md) for the tools, [llm-providers.md](llm-providers.md#path-c-bedrock-on-eks-through-terraform) for the Bedrock setup and the Terraform permissions, [notifications.md](notifications.md#path-c-the-agent-on-eks) for Slack, [configuration.md](configuration.md#path-c) for the settings, [deployment.md](deployment.md#path-c-the-eks-cluster) for the Helm chart, the webhook token, and the AWS infrastructure, and [troubleshooting.md](troubleshooting.md#by-path) for problems.

## Prerequisites

| Tool | Install |
| --- | --- |
| Git and GNU Make | [prerequisites.md](prerequisites.md#git-and-gnu-make) |
| Docker | [prerequisites.md](prerequisites.md#docker) |
| kubectl | [prerequisites.md](prerequisites.md#kubectl) |
| Helm 3.8 or later | [prerequisites.md](prerequisites.md#helm) |
| AWS CLI 2.27.42 or later | [prerequisites.md](prerequisites.md#aws-cli-v2) |
| Terraform 1.10 or later | [prerequisites.md](prerequisites.md#terraform) |

You also need:

- An AWS account on a paid plan, preferably a sandbox account that holds nothing else. The make targets print the account of your credentials but do not compare it with an expected account.
- An identity that may create the resources, signed in with `aws configure sso`. [Permissions to run Terraform](llm-providers.md#permissions-to-run-terraform) lists what it needs, and [AWS credentials](llm-providers.md#aws-credentials) shows how to sign in.
- Bedrock access to Claude Haiku 4.5, set up once per account as [Enable model access](llm-providers.md#enable-model-access) describes.

Docker builds the image for `linux/amd64`. On an Apple silicon Mac, Docker Desktop builds it through emulation, which is slower.

## Billable resources

AWS charges for these resources from their creation until `make aws-down` removes them, whether or not the agent investigates an alert:

| Resource | Charged by | Prices |
| --- | --- | --- |
| EKS control plane in standard support | Time | [Amazon EKS](https://aws.amazon.com/eks/pricing/) |
| Two Spot nodes | Time | [Amazon EC2 Spot](https://aws.amazon.com/ec2/spot/pricing/) |
| Two encrypted 20 GiB gp3 volumes | Provisioned size and time | [Amazon EBS](https://aws.amazon.com/ebs/pricing/) |
| NAT gateway and its public IPv4 address | Time and processed data | [Amazon VPC](https://aws.amazon.com/vpc/pricing/) |
| KMS key for the Secrets of the cluster | Time | [AWS KMS](https://aws.amazon.com/kms/pricing/) |
| Audit and authenticator logs of the control plane | Ingested and stored data | [Amazon CloudWatch](https://aws.amazon.com/cloudwatch/pricing/) |
| Agent images in the registry | Stored data | [Amazon ECR](https://aws.amazon.com/ecr/pricing/) |

Amazon Bedrock also charges for the tokens of each investigation, at the prices on the [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/).

Prices depend on the region and change over time, so check them before you deploy. With `budget_email`, Terraform also creates a budget that sends an email when the monthly spend of the account exceeds `budget_limit_usd`. The budget sends a message but does not stop any resource.

## Commands

Run every command from the root of the repository, in a terminal where `AWS_PROFILE` is exported, as [AWS credentials](llm-providers.md#aws-credentials) shows.

### Clone the repository

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
```

Git prints `Cloning into 'kube-triage-agent'...`.

### Check the prerequisites and the credentials

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
make aws-prereqs
```

Replace `YOUR_AWS_PROFILE` with the name of your AWS CLI profile, which `aws configure list-profiles` lists. You should see:

```text
Checking the prerequisites of the AWS deployment:
  aws        found
  terraform  found
  kubectl    found
  helm       found
  docker     found
AWS account and identity: 123456789012	arn:aws:sts::123456789012:assumed-role/...
All prerequisites of the AWS deployment are met.
```

with your own account ID and identity. A missing tool or expired credentials stop the check with a message.

### Make the first Bedrock call

Make the first call of [Enable model access](llm-providers.md#enable-model-access) with your identity, unless you have already done it in this account. It prints `OK`. The role of the agent cannot subscribe the account to the model, so the agent fails until this call has succeeded once.

### Configure Terraform

Copy the example variables. git ignores `terraform.tfvars`:

```sh
cp deploy/aws/terraform/terraform.tfvars.example deploy/aws/terraform/terraform.tfvars
```

The command prints nothing. `allowed_cidrs` is required. It lists the networks that may reach the Kubernetes API, usually only your own public IPv4 address. Find the address with:

```sh
curl https://checkip.amazonaws.com
```

It prints an address such as `198.51.100.7`. Open `deploy/aws/terraform/terraform.tfvars` in an editor and replace the example address on the `allowed_cidrs` line with yours, followed by `/32`:

```hcl
allowed_cidrs = ["YOUR_PUBLIC_IP/32"]
```

To receive an email when the monthly spend of the account exceeds `budget_limit_usd`, also set `budget_email` to your address. Behind a VPN or a corporate proxy, use the address that `curl https://checkip.amazonaws.com` prints while you are connected.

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

To use another model, follow [Path C: switch models](llm-providers.md#path-c-switch-models).

### Deploy

```sh
make aws-up
```

`make aws-up` prints these stages in order:

| Stage | What you should see |
| --- | --- |
| Prerequisites | The same output as `make aws-prereqs`. Check that the account is the one that you want to use. |
| Terraform init | `Terraform has been successfully initialized!` |
| Terraform plan | The plan, ending with `Plan: 65 to add, 0 to change, 0 to destroy.`, or 66 with a budget, and the question `Do you want to perform these actions?`. Type `yes` and press Enter. |
| Terraform apply | The progress of each resource, ending with `Apply complete!` and the outputs `agent_role_arn`, `bedrock_model`, `cluster_name`, `ecr_repository_url`, `kubernetes_version`, `region`, and `update_kubeconfig_command` |
| Kubeconfig | `Added new context kube-triage-aws to` your kubeconfig file, which also makes it the current context, then both nodes `Ready`, with their instance types and the capacity type `SPOT` |
| Image | `Login Succeeded` from the ECR login, the Docker build, and the push of a tag made of the version, the git revision, and the build time |
| Monitoring | The kube-prometheus-stack installation, `Applying the demo alert rules.`, and the pods of the `monitoring` namespace, all `Running` |
| Agent | The agent pod `Running` with `READY` `1/1`, and `The agent receives AWS credentials from EKS Pod Identity.` |

When a stage fails, fix the cause and run `make aws-up` again. Terraform and Helm only apply what is missing.

### Trigger a demo incident

```sh
kubectl --context kube-triage-aws create namespace demo
kubectl --context kube-triage-aws apply -f scenarios/crashloop/manifest.yaml
```

kubectl prints `namespace/demo created` and `deployment.apps/payments-api created`. The scenario deploys an app that exits on start because a required environment variable is missing. It only simulates an incident for this demo. With real workloads, the alert rules fire on real failures in the same way.

The `make scenario` targets work only on the kind cluster, so this path applies the manifests with kubectl. Every scenario except `hpa-maxed` works the same way. `hpa-maxed` needs metrics-server, which this cluster does not run.

### Watch the agent

```sh
kubectl --context kube-triage-aws --namespace kube-triage logs --follow deployment/kube-triage-agent
```

About two minutes after the scenario starts, the log shows `Alert queued for investigation` and `Investigation started`. The investigation usually takes less than a minute. The log then shows `Investigation completed` with `"generated_by": "llm"`, followed by the report with `Category: missing_config`. Press Ctrl+C to stop following.

## Verify

The setup works when the report ends with `Generated by llm using bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0`. These checks show each part on its own:

```sh
kubectl --context kube-triage-aws get nodes --label-columns eks.amazonaws.com/capacityType
kubectl --context kube-triage-aws --namespace kube-triage get pods
aws eks list-pod-identity-associations --region us-east-1 --cluster-name kube-triage
kubectl --context kube-triage-aws auth can-i get secrets --all-namespaces \
  --as system:serviceaccount:kube-triage:kube-triage-agent
```

The first command shows two nodes with `CAPACITYTYPE` `SPOT`, the second the agent pod `Running`, and the third one association for the `kube-triage-agent` service account. The last command prints `no`, because the agent cannot read Secrets.

Run the other scenarios with their manifests, such as `kubectl --context kube-triage-aws apply -f scenarios/oomkilled/manifest.yaml`. [scenarios/README.md](../scenarios/README.md) lists them. The agent investigates each alert once within the deduplication cooldown of 30 minutes.

Open the user interfaces through port-forwards, each in its own terminal:

```sh
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-prometheus 9090:9090
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-alertmanager 9093:9093
kubectl --context kube-triage-aws --namespace monitoring port-forward service/kube-prometheus-stack-grafana 3000:80
```

Prometheus is then at <http://localhost:9090>, Alertmanager at <http://localhost:9093>, and Grafana at <http://localhost:3000> with the user `admin` and the password from:

```sh
kubectl --context kube-triage-aws --namespace monitoring get secret kube-prometheus-stack-grafana \
  --output go-template='{{index .data "admin-password" | base64decode}}'
```

## Teardown

```sh
make aws-down
```

> [!WARNING]
> `make aws-down` uninstalls **every** Helm release in the cluster, including releases that this guide did not install, and deletes the `demo` namespace. It does this before Terraform asks for confirmation. Run it only when you want to remove the whole environment.

The target first checks the tools and the credentials and prints the AWS account. It then removes the Helm releases and the `demo` namespace, so that nothing that Kubernetes created in AWS blocks the deletion of the VPC. Finally, it runs `terraform destroy`, which prints a plan that destroys every resource in the Terraform state and asks for `yes`. The destruction ends with `Destroy complete!`. The script then removes the `kube-triage-aws` context from your kubeconfig and reminds you to check the billing console. If the cluster is unreachable, for example because your IP address changed, `make aws-down` skips the Kubernetes cleanup and still destroys everything with Terraform.

If a Helm release cannot be uninstalled, the target stops before Terraform runs, so the AWS resources remain and AWS continues to charge for them. Fix the cause and run `make aws-down` again, or destroy the resources directly:

```sh
terraform -chdir=deploy/aws/terraform destroy
```

AWS reports costs with a delay of up to 24 hours, so check the [Billing and Cost Management console](https://console.aws.amazon.com/costmanagement/home) after that time. List anything that still carries the project tag, with your region when you changed it:

```sh
aws resourcegroupstaggingapi get-resources --region us-east-1 \
  --tag-filters Key=Project,Values=kube-triage-agent \
  --query 'ResourceTagMappingList[].ResourceARN'
```

It prints an empty list, apart from the KMS key, which stays in the `PendingDeletion` state for 7 days before AWS deletes it. Deleted resources can appear in this list for a short while.

Terraform keeps its state in `deploy/aws/terraform/terraform.tfstate`, which git ignores. Keep that file until `make aws-down` has finished, because Terraform cannot destroy the resources without it. The file records the account ID and the settings of every resource, so do not share it. [deployment.md](deployment.md#terraform-state-in-amazon-s3) shows how to keep the state in S3 instead.

## Common errors

| Symptom | Fix |
| --- | --- |
| kubectl times out or reports `i/o timeout` | Your public IP address is no longer in `allowed_cidrs`. Update it and run Terraform again. [Details](troubleshooting.md#kubectl-times-out-against-eks) |
| `UnsupportedAvailabilityZoneException` during apply | Set two other zones in `availability_zones` and run `make aws-up` again. [Details](troubleshooting.md#terraform-reports-an-unsupported-availability-zone) |
| The node group stays in `CREATE_IN_PROGRESS` and then fails | Spot capacity is short. Add instance types or choose other zones. [Details](troubleshooting.md#the-eks-node-group-fails-to-start) |
| The report shows `AccessDeniedException` from Bedrock | Make the first Bedrock call with your identity, then work through the access checks. [Details](troubleshooting.md#the-agent-on-eks-gets-accessdeniedexception) |
| The report shows `ValidationException` with `on-demand throughput isn't supported` | The agent calls the model ID instead of an inference profile. Set `bedrock_inference_profile_id` and run `make aws-up` again. [Details](llm-providers.md#regions-and-inference-profiles) |
| `make aws-up` warns that the agent pod has no EKS Pod Identity credentials | Restart the agent pod. [Details](troubleshooting.md#the-agent-pod-has-no-eks-pod-identity-credentials) |
| No `Alert queued for investigation` line appears | Check the alert in Alertmanager through the port-forward. [Details](troubleshooting.md#no-report-appears) |
| `make aws-down` stops while it uninstalls a Helm release | Terraform has not run, so the AWS resources remain. Fix the cause and run it again, as [Teardown](#teardown) describes. |
