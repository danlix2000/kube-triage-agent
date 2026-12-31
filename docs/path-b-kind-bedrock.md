# Path B: kind with Amazon Bedrock

This guide runs a local Kubernetes cluster with kind, as in [Path A](path-a-kind-ollama.md), but the agent uses Claude on Amazon Bedrock instead of a local model. The agent runs on your machine with your own AWS identity, so no AWS credentials are stored in the cluster. It also uses your kubeconfig credentials instead of the read-only service account of the Helm chart. Its code only reads, as [security.md](security.md#read-only-access-to-kubernetes) explains.

Values that you must replace are written in capitals, such as `YOUR_AWS_PROFILE`. The text next to each one explains how to find it.

## What you get

- The kind cluster, the monitoring stack, and the demo scenarios of Path A.
- The agent on your machine, calling Claude Haiku 4.5 on Bedrock through the US inference profile, which writes a report in about 10 seconds.
- Two ways to start an investigation: the `kube-triage investigate` command, and the webhook server on your machine with a test alert in the format that Alertmanager sends.
- Reports in the terminal, and in Slack when you [enable it](notifications.md#path-b-the-server-on-your-machine).

Alertmanager in the cluster cannot reach a server on your machine, so investigations start from your terminal in this path. For the automatic flow from Alertmanager to an agent that uses Bedrock, use [Path C](path-c-eks-bedrock.md) for a new EKS cluster, or [Path D](existing-cluster.md#amazon-bedrock-on-an-existing-eks-cluster) for an EKS cluster that you already run. In both, EKS Pod Identity gives the agent in the cluster temporary AWS credentials.

**Shared guides:** [prerequisites.md](prerequisites.md) for the tools, [llm-providers.md](llm-providers.md#path-b-bedrock-from-your-machine) for the Bedrock setup, [notifications.md](notifications.md#path-b-the-server-on-your-machine) for Slack, [configuration.md](configuration.md#path-b) for the settings, and [troubleshooting.md](troubleshooting.md#by-path) for problems. [deployment.md](deployment.md#path-b-the-server-on-your-machine) does not apply, because the agent runs on your machine instead of from the Helm chart.

## Prerequisites

| Tool | Install |
| --- | --- |
| Git and GNU Make | [prerequisites.md](prerequisites.md#git-and-gnu-make) |
| Docker | [prerequisites.md](prerequisites.md#docker) |
| kind 0.33.0 or later | [prerequisites.md](prerequisites.md#kind) |
| kubectl | [prerequisites.md](prerequisites.md#kubectl) |
| Helm 3.8 or later | [prerequisites.md](prerequisites.md#helm) |
| uv | [prerequisites.md](prerequisites.md#uv) |
| AWS CLI 2.27.42 or later | [prerequisites.md](prerequisites.md#aws-cli-v2) |

You also need an AWS account on a paid plan, with a payment method. The machine needs about 4 GB of free memory for the cluster. No local model is involved.

## Cost

The cluster runs on your machine. Amazon Bedrock charges for the tokens of each investigation and nothing while no investigation runs. In the [recorded evaluation](evaluation.md#summary-per-model), an investigation with Claude Haiku 4.5 used 12,282 input and output tokens at the median. The [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/) lists the current prices.

## Commands

Run every command from the root of the repository.

### Clone the repository

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
```

Git prints `Cloning into 'kube-triage-agent'...`.

### Check the prerequisites

```sh
make prereqs
aws --version
```

`make prereqs` ends with `All prerequisites are installed.`, and `aws --version` prints `aws-cli/2.27.42` or a later version.

### Set up Bedrock access

Follow [Set up Amazon Bedrock](llm-providers.md#set-up-amazon-bedrock) in llm-providers.md. It signs you in with `aws configure sso`, gives your identity permission to invoke the model, and enables the model for your account. It is done once per account and ends with a test call that prints `OK`.

Then export the name of the AWS CLI profile that you created there. `aws configure list-profiles` lists the names of your profiles:

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
aws sts get-caller-identity
```

`aws sts get-caller-identity` prints your account ID and the ARN of your identity. Export `AWS_PROFILE` again in every new terminal that runs the agent.

### Configure the agent

The agent reads its settings from a `.env` file in the repository, which git ignores. Create it with the Bedrock provider, the region of the default inference profile, the kind cluster, and the local Prometheus port-forward. This replaces an existing `.env`:

```sh
cat > .env <<'EOF'
LLM_PROVIDER=bedrock
LLM_REGION=us-east-1
KUBE_TRIAGE_KUBE_CONTEXT=kind-kube-triage
KUBE_TRIAGE_PROMETHEUS_URL=http://localhost:9090
EOF
```

The command prints nothing. Keep `LLM_REGION` at a US region such as `us-east-1` for the default `us.` inference profile, even if you live elsewhere. [Regions and inference profiles](llm-providers.md#regions-and-inference-profiles) explains how to use an EU or another profile.

### Create the cluster and the monitoring stack

```sh
make cluster
make monitoring
```

`make cluster` ends with both nodes `Ready`. `make monitoring` ends with `Applying the demo alert rules.` and the pods of the `monitoring` namespace, all `Running`. The agent does not run in the cluster in this path, so `make image`, `make load`, and `make deploy` are not needed.

### Install the Python environment

```sh
make install
```

uv downloads Python 3.12 if needed, creates `.venv`, and ends with a line such as `Installed 107 packages`.

### Trigger a demo incident

```sh
make scenario NAME=crashloop
```

You should see `Applied the crashloop scenario. Expect the ContainerCrashLooping alert in Alertmanager.` The scenario only simulates an incident: it deploys an app that exits on start, because a required environment variable is missing.

### Forward Prometheus

Open a second terminal in the repository and run:

```sh
make prometheus
```

You should see `Open http://localhost:9090 to reach prometheus. Press Ctrl+C to stop.` followed by `Forwarding from 127.0.0.1:9090 -> 9090`. Leave it running. The agent reads the restart and memory metrics of the pod through it.

### Investigate the pod

Back in the first terminal, find the pod of the scenario and run the agent on it:

```sh
POD=$(kubectl --context kind-kube-triage --namespace demo get pods \
  --selector app.kubernetes.io/name=payments-api --output jsonpath='{.items[0].metadata.name}')
uv run kube-triage investigate --namespace demo --pod "$POD" --alert-name ContainerCrashLooping
```

After about 10 seconds, the command prints the report. It names the missing `DATABASE_URL` variable, shows `Category: missing_config`, and ends with a line such as:

```text
Generated by llm using bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0 with prompt v1 in 8.1s: 1 iterations, 0 tool calls, stop reason model_finished, 1 report attempts.
```

This line was captured with prompt v1, and the current prompt is v2. [validation.md](validation.md#recorded-reports) contains the complete report of this run. Its severity is `not provided`, because no alert supplied one.

Some scenarios break an object other than a pod, such as the Job of `job-failure` or the Service of `no-endpoints`. Name that object with `--label`, as its alert does, instead of `--pod`:

```sh
make scenario-reset
make scenario NAME=job-failure
uv run kube-triage investigate --namespace demo --alert-name JobFailed --label job_name=invoice-export
```

The Job reaches its backoff limit about a minute and a half after the scenario starts, so wait that long before you run the investigation. The report starts with `Triage report: JobFailed on Job demo/invoice-export`, and the agent reads the logs of the failed pods of the Job. [scenarios/README.md](../scenarios/README.md#investigate-a-scenario-from-your-terminal) shows the label for each kind of object. `hpa-maxed` needs metrics-server, so run `make metrics-server` once before you apply it.

To measure how well the model diagnoses every scenario, including the chaos scenarios, run `make eval` with the same AWS profile, as [evaluation.md](evaluation.md#amazon-bedrock) shows.

### Run the webhook server

The webhook server receives alerts in the format that Alertmanager sends, investigates them in the background, and passes each report to the notifiers. Open a third terminal in the repository, export your profile again, and start the server:

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
make run
```

The server writes JSON log lines: `Starting the webhook server` with `"llm": "bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0"`, `Investigation workers started`, and `Uvicorn running on http://127.0.0.1:8080`. Leave it running.

### Send a test alert

Back in the first terminal, post an alert for the pod of the scenario:

```sh
make send-test-alert POD="$POD"
```

You should see `202 Accepted` and a JSON body with `"outcome": "queued"` and an investigation ID. In the terminal of the server, the log shows `Investigation started`, then `Investigation completed`, and the report, this time with `Severity: critical` from the alert.

## Verify

The setup works when the report ends with `Generated by llm using bedrock/...`. A report that ends with `Generated by fallback` and an `Errors:` line was written from the raw evidence because Bedrock could not be called, and [Common errors](#common-errors) lists the causes.

Check that the server counted the tokens of the investigation:

```sh
curl --silent http://localhost:8080/metrics | grep kube_triage_llm_tokens_total
```

It prints the input and output tokens, such as `kube_triage_llm_tokens_total{type="input"} 6450.0`.

Send the same alert again with `make send-test-alert POD="$POD"`. The outcome is `duplicate`, because the server investigates an alert with the same fingerprint only once within 30 minutes.

The Bedrock charges appear in the [Billing and Cost Management console](https://console.aws.amazon.com/costmanagement/home) with a delay of up to a day.

## Teardown

Stop the server and the port-forward with Ctrl+C. Then delete the cluster and the settings file:

```sh
make clean
rm .env
```

`make clean` prints `Deleting cluster "kube-triage" ...`. Bedrock charges nothing while the agent does not run. To end the AWS session on this machine, run `aws sso logout`.

## Common errors

| Symptom | Fix |
| --- | --- |
| `AccessDeniedException` with `is not available for this account` | The account cannot use the model yet. [Work through the access checks](llm-providers.md#accessdeniedexception-model-is-not-available-for-this-account). |
| `AccessDeniedException` with `is not authorized to perform: bedrock:InvokeModel` | Your identity lacks the invoke permission. [Attach the policy](llm-providers.md#iam-policy-to-invoke-the-model). |
| `ValidationException` with `on-demand throughput isn't supported` or `The provided model identifier is invalid` | The model, the inference profile, and the region do not match. [Check the profile](llm-providers.md#regions-and-inference-profiles). |
| `Unable to locate credentials` or `NoCredentialsError` | `AWS_PROFILE` is not exported in this terminal. Export it again. |
| `Token has expired and refresh failed` or `Error when retrieving token from sso` | The SSO session expired. Run `aws sso login`. |
| `ThrottlingException` or `Too many tokens` | The tokens-per-minute quota is too low. [Check the quota](llm-providers.md#the-tokens-per-minute-quota-is-zero). |
| `make send-test-alert` prints `Could not reach http://localhost:8080/webhook/alertmanager` | The server is not running. Start it with `make run`. |
| kubectl fails with `net/http: TLS handshake timeout` after `make cluster` | A VPN or firewall blocks the `kind` Docker network. [Details](troubleshooting.md#kubectl-reports-a-tls-handshake-timeout) |
