# LLM providers

`LLM_PROVIDER` selects the model that investigates the alerts and writes the reports. [configuration.md](configuration.md) lists every LLM setting, and [agent.md](agent.md) describes how the agent uses the model.

| Provider | Default model | Notes |
| --- | --- | --- |
| `ollama` | `qwen3:8b` | The default, free and local. Use `qwen3:4b-instruct` on slower machines. Thinking is off unless `LLM_THINKING=true`. |
| `anthropic` | `claude-opus-5-5` | Needs `ANTHROPIC_API_KEY` or `LLM_API_KEY` and the `anthropic` extra. |
| `bedrock` | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | Claude Haiku 4.5 through the US inference profile, the same model as the [AWS deployment](aws-deployment.md#choose-the-model). Uses the standard AWS credentials and the `bedrock` extra. |
| `openai` | none, `LLM_MODEL` is required | Any OpenAI compatible endpoint through `LLM_BASE_URL`. Needs the `openai` extra. |
| `fake` | `fake` | Deterministic responses for tests and CI. It returns a fixed report with the category `unknown`. |

`make install` installs every extra. For a smaller installation, run `uv sync --extra anthropic` with only the extras you need.

## Amazon Bedrock

The `bedrock` provider calls the Converse API of Bedrock with the standard AWS credentials: the `AWS_` environment variables, a profile of the AWS CLI configuration in `AWS_PROFILE`, or EKS Pod Identity in the [AWS deployment](aws-deployment.md). The identity needs `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the inference profile and on the model behind it. [iam.tf](../deploy/aws/terraform/iam.tf) shows a policy that allows exactly these two actions.

### Models

Claude Haiku 4.5 is the default, because the newest Claude models often have a tokens-per-minute quota of zero on new AWS accounts, as [The tokens-per-minute quota is zero](#the-tokens-per-minute-quota-is-zero) explains. To use another model, set `LLM_MODEL` to its inference profile:

| Model | `LLM_MODEL` in a US region | Notes |
| --- | --- | --- |
| Claude Haiku 4.5, the default | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | Needs the Anthropic use case form once per account |
| Claude Haiku 5.5 | `us.anthropic.claude-haiku-5-5` | A lower price per token than Claude Haiku 4.5 |
| Claude Sonnet 5.5 | `us.anthropic.claude-sonnet-5-5` | Stronger reasoning. It always thinks before it answers. |
| Claude Opus 5.5 | `us.anthropic.claude-opus-5-5` | The highest quality |

All four support client-side tool calling, structured output, and the Converse API on Bedrock. [aws-deployment.md](aws-deployment.md#choose-the-model) compares their prices.

### Bedrock inference profiles

Claude models on Bedrock are called through an inference profile, whose ID is the model ID with a prefix, such as `us.anthropic.claude-haiku-4-5-20251001-v1:0` for `anthropic.claude-haiku-4-5-20251001-v1:0`. Calling the model ID directly fails, because these models offer no on-demand throughput in a single region.

The prefix must match the region in `LLM_REGION`. A `us.` profile works only from a US region such as `us-east-1`, and an `eu.` profile only from an EU region such as `eu-west-1`. A `global.` profile works from any region that it lists, and routes requests outside your geography. The Bedrock model card of each model lists its profiles and the source regions of each. With the default model, set `LLM_REGION` to a US region, or set `LLM_MODEL` to the profile for your region, for example:

```sh
export LLM_REGION=eu-west-1
export LLM_MODEL=eu.anthropic.claude-haiku-4-5-20251001-v1:0
```

A profile that does not match the region fails with a `ValidationException` from Bedrock, and the agent then writes its report from the evidence without the model.

### `AccessDeniedException: <model> is not available for this account`

Bedrock returns this error, in the agent log or from `aws bedrock-runtime converse`, when the account may not use the model yet. Work through the checks below in this order, with an administrator identity. The commands take the model ID without the profile prefix. Set the region and the model first:

```sh
REGION=us-east-1
MODEL_ID=anthropic.claude-haiku-4-5-20251001-v1:0
```

#### Submit the Anthropic use case form

Anthropic models earlier than Claude Opus 4.7, including Claude Haiku 4.5, need the Anthropic first-time use form once per account before their first call. Claude Haiku 5.5, Claude Sonnet 5.5, and Claude Opus 5.5 do not.

In the Bedrock console, open the [Anthropic provider page](https://console.aws.amazon.com/bedrock/home#/providers/anthropic), or choose an Anthropic model in the model catalog and open it in the playground. Choose **Submit use case details**, describe your intended use, give a website URL, and choose **Submit form**. For an individual, a GitHub profile or project URL is enough. A submission in the management account of an AWS Organization applies to every account in the organization.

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
| `authorizationStatus` | Whether the account is authorized to use the model: `AUTHORIZED` or `NOT_AUTHORIZED`. | Submit the use case form, and check that no service control policy of your AWS Organization denies Bedrock or AWS Marketplace actions. |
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

Anthropic models are third-party models that AWS bills through AWS Marketplace. The first call of a model, or the creation of its agreement, subscribes the account to it. That needs an identity with the `aws-marketplace:Subscribe`, `aws-marketplace:Unsubscribe`, and `aws-marketplace:ViewSubscriptions` permissions, and a valid payment method in the account. Later calls need only `bedrock:InvokeModel`, so the role of the agent has no Marketplace permissions, and you make the first call yourself, as [Bedrock model access](aws-deployment.md#bedrock-model-access) shows. If a policy limits `bedrock:InvokeModel` with condition keys, the first call must meet them.

Accounts on the AWS Free plan cannot use AWS Marketplace offers that can incur charges, and that can include the Anthropic models, because AWS bills them through AWS Marketplace. Check the plan in the Billing and Cost Management console, and [upgrade the account](https://console.aws.amazon.com/billing/home?#/freetier/upgrade) to the paid plan with **Upgrade account** to use them.

#### The tokens-per-minute quota is zero

When every field shows `AVAILABLE` or `AUTHORIZED` and calls still fail, check the tokens-per-minute quota. Bedrock limits the tokens per minute of each model in each region, and the quotas of an account can be lower than the defaults, depending on its age and history. The newest models often have a quota of zero on new accounts, which blocks every call. List the quotas of the model:

```sh
aws service-quotas list-service-quotas --region "$REGION" --service-code bedrock \
  --query "Quotas[?contains(QuotaName, 'tokens per minute') && contains(QuotaName, 'Claude Haiku 4.5')].[QuotaName, QuotaCode, Value]" \
  --output table
```

Replace `Claude Haiku 4.5` with the name of your model, such as `Claude Sonnet 5.5`. A `us.` profile uses the quota named `Cross-region model inference tokens per minute for Anthropic Claude Haiku 4.5`, with the code `L-58BE175A`, and a `global.` profile the quota that starts with `Global cross-region`. A value of `0.0` means that the account cannot call the model in this region.

Request an increase with the quota code from the list. An investigation of the agent uses up to about 100,000 tokens within a few minutes, so 200,000 tokens per minute is enough:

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

Until AWS raises the quota, switch to a model whose quota is above zero. Locally, set `LLM_MODEL` to its inference profile. In the AWS deployment, set `bedrock_model_id` and `bedrock_inference_profile_id` in `terraform.tfvars` and run `make aws-up`, as [Choose the model](aws-deployment.md#choose-the-model) shows. Run the checks on this page for the new model, too.
