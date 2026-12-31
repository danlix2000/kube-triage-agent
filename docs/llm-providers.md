# LLM providers

`LLM_PROVIDER` selects the model that investigates the alerts and writes the reports. [configuration.md](configuration.md#language-model) lists every `LLM_` variable, and [architecture.md](architecture.md#the-agent) describes how the agent uses the model.

| Provider | Default model | Credentials | Used by |
| --- | --- | --- | --- |
| `ollama` | `qwen3:8b` | None | [Path A](path-a-kind-ollama.md), the default, and [Path D](existing-cluster.md) with your Ollama endpoint |
| `bedrock` | `us.anthropic.claude-haiku-4-5-20251001-v1:0`, Claude Haiku 4.5 through the US inference profile | The standard AWS credentials | [Path B](path-b-kind-bedrock.md), [Path C](path-c-eks-bedrock.md), and [Path D](existing-cluster.md) on EKS |
| `anthropic` | `claude-opus-5-5` | `ANTHROPIC_API_KEY` or `LLM_API_KEY` | [Path D](existing-cluster.md) |
| `openai` | None, `LLM_MODEL` is required | `OPENAI_API_KEY` or `LLM_API_KEY` | Any OpenAI compatible endpoint through `LLM_BASE_URL`, in [Path D](existing-cluster.md) |
| `fake` | `fake` | None | Tests and CI. It returns a fixed report with the category `unknown`. |

Every provider needs a model that calls tools. `make install` and the container image include every provider. For a smaller local installation, run `uv sync --extra bedrock` with only the extras you need: `anthropic`, `bedrock`, or `openai`.

## By path

### Path A: Ollama in the kind cluster

[Path A](path-a-kind-ollama.md) runs the agent in the kind cluster with Ollama on your machine, so it needs no account and no credentials. Choose the model before `make up`, which passes `LLM_MODEL` to the agent:

```sh
ollama pull qwen3:4b-instruct
export LLM_MODEL=qwen3:4b-instruct
make up
```

Leave `LLM_MODEL` unset to use `qwen3:8b` on a machine with a GPU. [Ollama](#ollama) describes the models and the time limits. The Bedrock, Anthropic, and OpenAI sections do not apply to Path A: the agent in kind would need cloud credentials stored in the cluster, which this project avoids. For Bedrock with a kind cluster, use Path B, which calls Bedrock from your machine. `LLM_PROVIDER=fake make deploy` replaces the model with a fixed report, which checks the path from Alertmanager to the report without Ollama.

### Path B: Bedrock from your machine

[Path B](path-b-kind-bedrock.md) runs the agent on your machine with your own AWS identity. Work through all three parts of [Set up Amazon Bedrock](#set-up-amazon-bedrock): sign in with `aws configure sso`, attach the invoke policy to your identity, and enable the model. Then select Bedrock and its region in the `.env` file of the repository, as [Configure the agent](path-b-kind-bedrock.md#configure-the-agent) shows, and export `AWS_PROFILE` in every terminal that runs the agent.

Ollama does not apply to Path B. [Permissions to run Terraform](#permissions-to-run-terraform) does not apply either, because Path B creates no AWS resources.

### Path C: Bedrock on EKS through Terraform

[Path C](path-c-eks-bedrock.md) runs the agent on EKS with credentials from EKS Pod Identity. Terraform creates the IAM role of the agent and its invoke policy, so [IAM policy to invoke the model](#iam-policy-to-invoke-the-model) does not apply. Your own identity needs [AWS credentials](#aws-credentials), the [permissions to run Terraform](#permissions-to-run-terraform), and the first call of [Enable model access](#enable-model-access), which the role of the agent cannot make. The model comes from `bedrock_model_id` and `bedrock_inference_profile_id` in `terraform.tfvars`, as [Switch models](#path-c-switch-models) shows. Ollama does not apply to Path C.

### Path D: your choice of model in an existing cluster

[Path D](existing-cluster.md) supports three models, each set in your values file:

| Model | What to do |
| --- | --- |
| Bedrock on an existing EKS cluster | All three parts of [Set up Amazon Bedrock](#set-up-amazon-bedrock), with the invoke policy attached to the role of the agent, then the role and the Pod Identity association of [Amazon Bedrock on an existing EKS cluster](existing-cluster.md#amazon-bedrock-on-an-existing-eks-cluster) |
| The Anthropic API | A Secret with `ANTHROPIC_API_KEY`, as [The Anthropic API](existing-cluster.md#the-anthropic-api) shows |
| An Ollama endpoint that you run | The URL in `llm.baseUrl`, as [An existing Ollama endpoint](existing-cluster.md#an-existing-ollama-endpoint) shows |

[Permissions to run Terraform](#permissions-to-run-terraform) does not apply to Path D, because Path D creates no AWS infrastructure.

## Ollama

Ollama runs open models on your own machine. [Path A](path-a-kind-ollama.md) sets it up.

| Model | Download | Use |
| --- | --- | --- |
| `qwen3:8b`, the default | 5.2 GB, about 6 GB of memory | The larger model, for machines with a GPU or Apple silicon. It is slow on a CPU. |
| `qwen3:4b-instruct` | 2.5 GB, about 3 GB of memory | The faster model, for machines with 8 GB of memory or without a GPU |

The [recorded evaluation](evaluation.md#results) covers `qwen3:4b-instruct` only, so no accuracy has been measured for `qwen3:8b`.

Select the smaller model with `LLM_MODEL=qwen3:4b-instruct`. For the agent in the kind cluster, export it before `make deploy` or `make up`.

`LLM_THINKING` controls the thinking mode of Ollama models and is `false` by default. Hybrid models such as `qwen3:8b` then answer without reasoning, which keeps CPU-only machines fast. Avoid the `qwen3:4b` tag: it is a thinking-only model that reasons even when thinking is off. The agent removes that reasoning before it parses a reply, but the extra output makes every request slower. `qwen3:4b-instruct` is built without thinking.

`LLM_CONTEXT_WINDOW` sets the context window that Ollama allocates, 8192 tokens by default. The agent keeps the investigation small enough to fit, so a larger window uses more memory and allows longer investigations.

A laptop CPU without a GPU needs several minutes for one investigation, so the agent gives Ollama 900 seconds for each request and for the investigation loop by default, against 300 seconds for hosted providers. `LLM_TIMEOUT_SECONDS` and `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS` change both limits. In the recorded evaluation, `qwen3:4b-instruct` needed 757.5 seconds for an investigation at the median on a CPU-only laptop with 8 cores, and no run reached a time limit. The larger `qwen3:8b` can exceed the limits on such a machine. A request that reaches its limit is cancelled, which also stops the generation in Ollama, and a model that is too slow for the limits produces a report from the evidence alone, as [architecture.md](architecture.md#failure-handling) describes.

## Anthropic API

```sh
export LLM_PROVIDER=anthropic
export ANTHROPIC_API_KEY=YOUR_ANTHROPIC_API_KEY
```

Create the key in the [Claude Console](https://console.anthropic.com/settings/keys) under **API keys**. In a cluster, put `ANTHROPIC_API_KEY` in the Secret that `existingSecret` names, as [deployment.md](deployment.md#secrets) shows, never in a values file.

## OpenAI compatible endpoints

```sh
export LLM_PROVIDER=openai
export LLM_BASE_URL=https://api.openai.com/v1
export LLM_MODEL=YOUR_MODEL_NAME
export OPENAI_API_KEY=YOUR_API_KEY
```

`LLM_BASE_URL` can point to any server that implements the OpenAI chat completions API with tool calling, such as vLLM or LiteLLM. Use the model name that the server expects. A server without authentication needs no key.

## Amazon Bedrock

The `bedrock` provider calls the Converse API of Bedrock with the standard AWS credentials: a profile of the AWS CLI in `AWS_PROFILE`, the `AWS_` environment variables, or EKS Pod Identity in the cluster of [Path C](path-c-eks-bedrock.md). `LLM_REGION` selects the region, and `LLM_MODEL` the inference profile.

### Set up Amazon Bedrock

Do this once per AWS account:

1. [Sign in with the AWS CLI](#aws-credentials).
2. [Give the identity that calls Bedrock permission to invoke the model](#iam-policy-to-invoke-the-model).
3. [Enable the model for the account](#enable-model-access), which ends with a test call that prints `OK`.

| Path | Parts that apply |
| --- | --- |
| [Path A](path-a-kind-ollama.md) | None. Path A uses Ollama. |
| [Path B](path-b-kind-bedrock.md) | All three, with the invoke policy attached to your own identity |
| [Path C](path-c-eks-bedrock.md) | 1 and 3. Terraform creates the invoke policy for the role of the agent. |
| [Path D](existing-cluster.md) | All three, with the invoke policy attached to the role of the agent |

### AWS credentials

Use short-lived credentials from IAM Identity Center with `aws configure sso`. They expire after a few hours, and nothing secret is stored on your disk for longer. Avoid long-lived access keys of an IAM user: anyone who copies them keeps access until you delete them.

```sh
aws configure sso
```

The command asks for these values:

| Prompt | What to enter |
| --- | --- |
| `SSO session name` | Any name, such as `my-sso` |
| `SSO start URL` | The AWS access portal URL of your organisation, such as `https://d-1234567890.awsapps.com/start`. Find it in the IAM Identity Center console under **Settings**, **Identity source**, or in the invitation email. |
| `SSO region` | The region of IAM Identity Center, shown next to the start URL in the console |
| `SSO registration scopes` | Press Enter to accept `sso:account:access` |

A browser opens to sign in and approve the request. Back in the terminal, choose the account and the role, then enter `us-east-1` as the default client region, `json` as the output format, and a profile name, such as `kube-triage`. Use that profile in every terminal that runs the agent, and check it:

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
aws sts get-caller-identity
```

Replace `YOUR_AWS_PROFILE` with the profile name that you entered. `aws configure list-profiles` lists the names. The second command prints your account ID and the ARN of your identity. When the session expires, commands fail with `Token has expired`, and `aws sso login` signs you in again.

If your account does not use IAM Identity Center, enable it in the [IAM Identity Center console](https://console.aws.amazon.com/singlesignon/home), create a user, and assign it to the account with a permission set. A single standalone account can use IAM Identity Center too.

### IAM policy to invoke the model

The identity that runs the agent needs `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the inference profile and on the model behind it. The Converse API uses the same actions. This policy allows exactly that for the default model in `us-east-1`. The `us.` profile routes each request to `us-east-1`, `us-east-2`, or `us-west-2`, so the model ARN matches every region, and the condition allows it only through the profile:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeInferenceProfile",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": "arn:aws:bedrock:us-east-1:ACCOUNT_ID:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0"
    },
    {
      "Sid": "InvokeModelThroughInferenceProfile",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": "arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0",
      "Condition": {
        "StringEquals": {
          "bedrock:InferenceProfileArn": "arn:aws:bedrock:us-east-1:ACCOUNT_ID:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0"
        }
      }
    }
  ]
}
```

`ACCOUNT_ID` is your 12-digit account ID. These commands write the policy with your account ID filled in and create it as a customer managed policy named `kube-triage-bedrock-invoke`:

```sh
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
PROFILE_ARN="arn:aws:bedrock:us-east-1:${ACCOUNT_ID}:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0"
MODEL_ARN="arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0"
cat > bedrock-invoke-policy.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeInferenceProfile",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": "${PROFILE_ARN}"
    },
    {
      "Sid": "InvokeModelThroughInferenceProfile",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": "${MODEL_ARN}",
      "Condition": {"StringEquals": {"bedrock:InferenceProfileArn": "${PROFILE_ARN}"}}
    }
  ]
}
EOF
aws iam create-policy --policy-name kube-triage-bedrock-invoke \
  --policy-document file://bedrock-invoke-policy.json
```

The last command prints the policy with its `Arn`. The file `bedrock-invoke-policy.json` contains your account ID, so delete it afterwards or keep it out of your commits. Attach the policy to the identity that runs the agent: to an IAM role with `aws iam attach-role-policy`, or, for IAM Identity Center, to the permission set of your user as a customer managed policy with the same name. An identity with the `AdministratorAccess` policy needs no extra policy. For another model or region, replace the region, the profile, and the model ID in all three variables.

In [Path C](path-c-eks-bedrock.md), Terraform creates the same policy for the agent from [iam.tf](../deploy/aws/terraform/iam.tf), and only the service account of the agent can use it.

### Permissions to run Terraform

`make aws-up` and `make aws-down` in [Path C](path-c-eks-bedrock.md) create and destroy the whole environment, which needs far more than invoking a model. Use an identity with the `AdministratorAccess` policy in a sandbox account. A narrower identity needs permission to create, describe, tag, and delete these resources:

| Service | Resources |
| --- | --- |
| Amazon EC2 | VPC, subnets, route tables, internet gateway, NAT gateway, Elastic IP address, security groups, and launch templates |
| Amazon EKS | Cluster, managed node group, add-ons, access entries, and the Pod Identity association |
| IAM | Roles and policies of the cluster, the nodes, and the agent, the service-linked roles of EKS, and `iam:PassRole` for those roles |
| AWS KMS | The key and alias that encrypt Kubernetes Secrets |
| CloudWatch Logs | The log group of the control plane logs |
| Amazon ECR | The repository and its lifecycle policy, plus `ecr:GetAuthorizationToken` and the image push of `make aws-up` |
| AWS Budgets | The monthly budget, only when `budget_email` is set |
| AWS STS | `sts:GetCallerIdentity` |

The identity that runs Terraform becomes the administrator of the cluster, so run `make aws-up` and `make aws-down` with the same identity.

### Enable model access

Bedrock offers Anthropic models in every account, but two things have to happen once per account before the first call.

Claude Haiku 4.5 needs the Anthropic use case form. Open the [Anthropic provider page](https://console.aws.amazon.com/bedrock/home#/providers/anthropic) of the Bedrock console, choose **Submit use case details**, describe your intended use, give a website URL, and choose **Submit form**. For an individual, a GitHub profile or project URL is enough. A submission in the management account of an AWS Organization applies to every account in it. Claude Haiku 5.5, Claude Sonnet 5.5, and Claude Opus 5.5 need no form.

The first call of a model subscribes the account to it through AWS Marketplace. That call needs the `aws-marketplace:Subscribe`, `aws-marketplace:Unsubscribe`, and `aws-marketplace:ViewSubscriptions` permissions, which the agent's own policy does not include on purpose. Make the first call once with your administrator identity:

```sh
aws bedrock-runtime converse \
  --region us-east-1 \
  --model-id us.anthropic.claude-haiku-4-5-20251001-v1:0 \
  --messages '[{"role": "user", "content": [{"text": "Reply with the word OK."}]}]' \
  --query 'output.message.content[?text].text' \
  --output text
```

It prints `OK`. The query keeps only the text of the reply, because a model that thinks adds a reasoning block before its answer. Each model is a separate subscription, so repeat the call with the inference profile of every other model that you configure. If it fails with `AccessDeniedException`, work through [the access checks](#accessdeniedexception-model-is-not-available-for-this-account).

### Regions and inference profiles

Claude models on Bedrock are called through an inference profile, whose ID is the model ID with a prefix, such as `us.anthropic.claude-haiku-4-5-20251001-v1:0` for `anthropic.claude-haiku-4-5-20251001-v1:0`. Calling the model ID directly fails with `on-demand throughput isn't supported`, because these models offer no on-demand throughput in a single region.

The prefix must match the region in `LLM_REGION`:

| Prefix | Works from | Routes requests to |
| --- | --- | --- |
| `us.` | A US region, such as `us-east-1` | US regions |
| `eu.` | An EU region, such as `eu-west-1` | EU regions |
| `global.` | Any region that the profile lists | Any commercial region, also outside your geography |

Further geographic prefixes exist for some models, such as for Asia Pacific. The Bedrock model card of each model lists its profiles and their source regions. A profile that does not match the region fails with a `ValidationException`. With the default model, keep `LLM_REGION` at a US region, or set both variables for your geography, for example:

```sh
export LLM_REGION=eu-west-1
export LLM_MODEL=eu.anthropic.claude-haiku-4-5-20251001-v1:0
```

List the profiles that exist in a region with:

```sh
aws bedrock list-inference-profiles --region us-east-1 \
  --query 'inferenceProfileSummaries[].inferenceProfileId' --output text
```

### Models

These Claude models support tool calling, structured output, and the Converse API on Bedrock. Only the default model has recorded results with this project, as [validation.md](validation.md#areas-without-validation) states:

| Model | Inference profile in a US region | Use |
| --- | --- | --- |
| Claude Haiku 4.5, the default | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | Low latency, and a tokens-per-minute quota above zero on most new accounts. Needs the use case form. |
| Claude Haiku 5.5 | `us.anthropic.claude-haiku-5-5` | The newer model of the Haiku family, where the account has a quota for it |
| Claude Sonnet 5.5 | `us.anthropic.claude-sonnet-5-5` | Stronger reasoning. It always thinks before it answers, which adds output tokens. |
| Claude Opus 5.5 | `us.anthropic.claude-opus-5-5` | The largest of these models, for incidents with ambiguous or conflicting evidence |

Bedrock charges per input and output token, at the prices on the official [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/). In the recorded evaluation, an investigation with the default model used 12,282 tokens at the median. The agent limits the conversation to 40,000 characters and 5 model turns, which caps the input of one investigation at about 85,000 tokens.

[design-decisions.md](design-decisions.md#claude-haiku-45-as-the-default-bedrock-model) explains why Claude Haiku 4.5 is the default. It is an older model, so check its lifecycle status on its [model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-4-5.html) from time to time.

### Switch models

For a Bedrock model, check the tokens-per-minute quota of the new model first, as [The tokens-per-minute quota is zero](#the-tokens-per-minute-quota-is-zero) shows, and make its first call as in [Enable model access](#enable-model-access).

#### Path A: switch models

Download the model in Ollama and deploy the agent with it:

```sh
ollama pull qwen3:8b
LLM_MODEL=qwen3:8b make deploy
```

#### Path B: switch models

Set `LLM_MODEL` in `.env` or in the environment, and extend the IAM policy of your identity to the new profile and model, unless it has broader permissions:

```sh
export LLM_MODEL=us.anthropic.claude-haiku-5-5
```

#### Path C: switch models

The IAM policy of the agent allows exactly one model, so change the model in Terraform. Add both lines to `deploy/aws/terraform/terraform.tfvars`, with the model ID and the inference profile from the table:

```hcl
bedrock_model_id             = "anthropic.claude-haiku-5-5"
bedrock_inference_profile_id = "us.anthropic.claude-haiku-5-5"
```

Then run `make aws-up`. Terraform changes the IAM policy in place, and Helm restarts the agent with the new model, because `make aws-up` passes the region and the profile from Terraform to the agent.

#### Path D: switch models

Set `llm.model` in `my-values.yaml` and apply it with the install command of [Path D](existing-cluster.md#install). For Bedrock, first write `bedrock-invoke-policy.json` again with the new profile and model, as [IAM policy to invoke the model](#iam-policy-to-invoke-the-model) shows, and make it the default version of the policy of the agent:

```sh
aws iam create-policy-version --set-as-default \
  --policy-arn "arn:aws:iam::$(aws sts get-caller-identity --query Account --output text):policy/kube-triage-bedrock-invoke" \
  --policy-document file://bedrock-invoke-policy.json
```

For Ollama, download the new model on your endpoint first.

### `AccessDeniedException: <model> is not available for this account`

Bedrock returns this error, in the report of the agent or from `aws bedrock-runtime converse`, when the account may not use the model yet. Work through these checks in order, with an administrator identity. The commands take the model ID without the profile prefix. Set the region and the model first:

```sh
REGION=us-east-1
MODEL_ID=anthropic.claude-haiku-4-5-20251001-v1:0
```

#### Submit the Anthropic use case form

Anthropic models earlier than Claude Opus 4.7, including Claude Haiku 4.5, need the use case form once per account, as [Enable model access](#enable-model-access) describes.

#### Check the availability of the model

```sh
aws bedrock get-foundation-model-availability --region "$REGION" --model-id "$MODEL_ID"
```

The command needs AWS CLI 2.27.42 or later. A model that the account can use returns:

```json
{
    "modelId": "anthropic.claude-haiku-4-5-20251001-v1:0",
    "agreementAvailability": {
        "status": "AVAILABLE"
    },
    "authorizationStatus": "AUTHORIZED",
    "entitlementAvailability": "AVAILABLE",
    "regionAvailability": "AVAILABLE"
}
```

| Field | Meaning | When it is not available |
| --- | --- | --- |
| `agreementAvailability.status` | The model access agreement of the account. `AVAILABLE` means that it exists, `PENDING` that it is still being set up, `NOT_AVAILABLE` that there is none, and `ERROR` that it could not be completed, with the reason in `errorMessage`. | Create the agreement for `NOT_AVAILABLE`, wait for `PENDING`, and read `errorMessage` for `ERROR`. |
| `authorizationStatus` | Whether the account is authorised to use the model: `AUTHORIZED` or `NOT_AUTHORIZED`. | Submit the use case form, and check that no service control policy of your AWS Organization denies Bedrock or AWS Marketplace actions. |
| `entitlementAvailability` | Whether the account holds the AWS Marketplace entitlement for the model, which the subscription creates: `AVAILABLE` or `NOT_AVAILABLE`. | Check the AWS Marketplace permissions and the account plan. |
| `regionAvailability` | Whether Bedrock offers the model in the region: `AVAILABLE` or `NOT_AVAILABLE`. | Use a region that the model card lists, with the matching profile prefix. |

#### Create the agreement

When `agreementAvailability.status` is `NOT_AVAILABLE`, create the agreement. List the offers first, and review the rate card and the legal terms in `termDetails`, because creating the agreement accepts them:

```sh
aws bedrock list-foundation-model-agreement-offers --region "$REGION" --model-id "$MODEL_ID"
```

Then create the agreement with the token of the offer:

```sh
OFFER_TOKEN=$(aws bedrock list-foundation-model-agreement-offers --region "$REGION" \
  --model-id "$MODEL_ID" --query 'offers[0].offerToken' --output text)
aws bedrock create-foundation-model-agreement --region "$REGION" \
  --model-id "$MODEL_ID" --offer-token "$OFFER_TOKEN"
```

It prints the model ID. Creating the agreement subscribes the account through AWS Marketplace, so it needs the permissions in [Check the AWS Marketplace permissions and the account plan](#check-the-aws-marketplace-permissions-and-the-account-plan).

#### Wait until the agreement is available

After you submit the use case form or create the agreement, `agreementAvailability.status` can be `PENDING` for up to 15 minutes, and every call returns `AccessDeniedException` until it becomes `AVAILABLE`. AWS sends an email when the agreement is set up. Wait for it with:

```sh
until [ "$(aws bedrock get-foundation-model-availability --region "$REGION" \
  --model-id "$MODEL_ID" --query 'agreementAvailability.status' --output text)" = AVAILABLE ]
do
    sleep 60
done
```

#### Check the AWS Marketplace permissions and the account plan

Anthropic models are third-party models that AWS bills through AWS Marketplace. The first call of a model, or the creation of its agreement, subscribes the account to it. That needs an identity with the `aws-marketplace:Subscribe`, `aws-marketplace:Unsubscribe`, and `aws-marketplace:ViewSubscriptions` permissions, and a valid payment method in the account. Later calls need only `bedrock:InvokeModel`. If a policy limits `bedrock:InvokeModel` with condition keys, the first call must meet them.

Accounts on the AWS Free plan cannot use AWS Marketplace offers that can incur charges, and that can include the Anthropic models. Check the plan in the Billing and Cost Management console, and [upgrade the account](https://console.aws.amazon.com/billing/home?#/freetier/upgrade) to the paid plan with **Upgrade account** to use them.

#### The tokens-per-minute quota is zero

When every field shows `AVAILABLE` or `AUTHORIZED` and calls still fail, check the tokens-per-minute quota. Bedrock limits the tokens per minute of each model in each region, and the quotas of an account can be lower than the defaults, depending on its age and history. The newest models often have a quota of zero on new accounts, which blocks every call. List the quotas of the model:

```sh
aws service-quotas list-service-quotas --region "$REGION" --service-code bedrock \
  --query "Quotas[?contains(QuotaName, 'tokens per minute') && contains(QuotaName, 'Claude Haiku 4.5')].[QuotaName, QuotaCode, Value]" \
  --output table
```

Replace `Claude Haiku 4.5` with the name of your model, such as `Claude Haiku 5.5`. A `us.` profile uses the quota named `Cross-region model inference tokens per minute for Anthropic Claude Haiku 4.5`, with the code `L-58BE175A`, and a `global.` profile the quota that starts with `Global cross-region`. A value of `0.0` means that the account cannot call the model in this region.

Request an increase with the quota code from the list. An investigation uses up to about 100,000 tokens within a few minutes, so 200,000 tokens per minute is enough:

```sh
aws service-quotas request-service-quota-increase --region "$REGION" --service-code bedrock \
  --quota-code L-58BE175A --desired-value 200000
```

You can also request it in the [Service Quotas console](https://console.aws.amazon.com/servicequotas/home) under **AWS services**, **Amazon Bedrock**. AWS reviews each request and does not grant it automatically, and accounts that already use their quota get priority. Follow the request with:

```sh
aws service-quotas list-requested-service-quota-change-history-by-quota --region "$REGION" \
  --service-code bedrock --quota-code L-58BE175A \
  --query 'RequestedQuotas[].[QuotaName, DesiredValue, Status]' --output table
```

Until AWS raises the quota, use a model whose quota is above zero, as [Switch models](#switch-models) shows, and run these checks for that model, too.
