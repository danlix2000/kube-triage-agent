# Slack notifications

The agent passes every report to the notifiers in `NOTIFIERS`. The `console` notifier, the default, prints the report to the log. The `slack` notifier posts it to a Slack channel through an incoming webhook. This guide sets up Slack for the agent on your machine, in the kind cluster of [Path A](path-a-kind-ollama.md), and on the EKS cluster of [Path C](path-c-eks-bedrock.md).

## Create a Slack app and an incoming webhook

An incoming webhook is a URL that posts messages to one channel. You need permission to install apps in the Slack workspace. In some workspaces, an administrator has to approve the app first.

1. Open <https://api.slack.com/apps> and sign in to your workspace.
2. Choose **Create New App**, then **From scratch**.
3. Enter an app name, such as `kube-triage-agent`, pick your workspace, and choose **Create App**.
4. In the menu on the left, under **Features**, open **Incoming Webhooks** and turn on **Activate Incoming Webhooks**.
5. Choose **Add New Webhook** at the bottom of the page, select the channel for the reports, and choose **Allow**.
6. Back on the **Incoming Webhooks** page, copy the new URL from the **Webhook URL** column. It has the form `https://hooks.slack.com/services/T.../B.../...`.

Anyone with the URL can post to the channel, so treat it as a password. Do not commit it, paste it into an issue, or put it in a Helm values file.

Load the URL into your shell without writing it to the shell history. The first command waits for input without showing it. Paste the URL and press Enter:

```sh
read -rs SLACK_WEBHOOK_URL
export SLACK_WEBHOOK_URL
```

Check the webhook with a test message:

```sh
curl --silent --header 'Content-Type: application/json' \
  --data '{"text": "Test message from kube-triage-agent"}' "$SLACK_WEBHOOK_URL"
```

Slack answers `ok`, and the message appears in the channel. Run the commands below in the same terminal, where `SLACK_WEBHOOK_URL` is set.

## Run the server on your machine

The webhook server reads `NOTIFIERS` and `SLACK_WEBHOOK_URL` from the environment. With the kind cluster of [Path A](path-a-kind-ollama.md) running, start the server with Slack and the local Ollama:

```sh
export NOTIFIERS=console,slack
KUBE_TRIAGE_KUBE_CONTEXT=kind-kube-triage make run
```

On a machine without a GPU, also export `LLM_MODEL=qwen3:4b-instruct`, `KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS=900`, and `LLM_TIMEOUT_SECONDS=900`, as [Path A](path-a-kind-ollama.md#raise-the-time-limits-on-a-machine-without-a-gpu) explains. For [Path B](path-b-kind-bedrock.md), export `AWS_PROFILE` as well. The `.env` file of Path B already selects Bedrock and the cluster. The server logs `Investigation workers started` with `"notifiers": ["console", "slack"]`. If it exits with `Invalid server configuration`, `SLACK_WEBHOOK_URL` is not set in this terminal.

In a second terminal, apply a scenario and send a test alert for its pod:

```sh
make scenario NAME=crashloop
POD=$(kubectl --context kind-kube-triage --namespace demo get pods \
  --selector app.kubernetes.io/name=payments-api --output jsonpath='{.items[0].metadata.name}')
make send-test-alert POD="$POD"
```

`make send-test-alert` prints `202 Accepted`. When the investigation finishes, the server logs `Notification sent` with `"notifier": "slack"`, and the report appears in the channel. With a local model on a CPU without a GPU, this takes about 10 minutes.

## Enable Slack in the cluster

In a cluster, the agent reads `SLACK_WEBHOOK_URL` from a Kubernetes Secret, and the Helm chart never takes the URL as a value. Set the context of your cluster first:

| Cluster | Command |
| --- | --- |
| kind, Path A | `CONTEXT=kind-kube-triage` |
| EKS, Path C | `CONTEXT=kube-triage-aws` |

```sh
CONTEXT=kind-kube-triage
```

### Store the webhook URL in a Secret

Create a Secret named `kube-triage-agent` in the namespace of the agent. The URL goes through standard input, so it does not appear in the process list:

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --context "$CONTEXT" --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin
```

kubectl prints `secret/kube-triage-agent created`. Every key of the Secret becomes an environment variable of the agent, so the key must be exactly `SLACK_WEBHOOK_URL`. The agent never reads Secrets through the Kubernetes API: the kubelet injects the value into the container when the pod starts.

### Enable the slack notifier

Upgrade the release with two values: `existingSecret` names the Secret, and `config.notifiers` adds `slack`. `--reuse-values` keeps every other value of the release, such as the image and the model:

```sh
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent \
  --kube-context "$CONTEXT" \
  --namespace kube-triage \
  --reuse-values \
  --set-string existingSecret=kube-triage-agent \
  --set-string 'config.notifiers=console\,slack' \
  --wait
```

Helm prints `Release "kube-triage-agent" has been upgraded.` and the notes of the chart. The backslash keeps Helm from reading the comma as a separator between two values. Check that the new pod uses both notifiers:

```sh
kubectl --context "$CONTEXT" --namespace kube-triage logs deployment/kube-triage-agent | grep 'Investigation workers started'
```

The line contains `"notifiers": ["console", "slack"]`.

`make deploy` and `make aws-up` install the release with their own values and reset these two. Run the `helm upgrade` command again after either of them.

### Trigger a scenario

The upgrade started a new pod, which has not seen any alert yet. Alertmanager, however, sends an alert that is already firing again only after an hour. Start a new incident, so that a new alert fires.

On kind:

```sh
make scenario-reset
make scenario NAME=crashloop
```

On EKS:

```sh
kubectl --context kube-triage-aws delete namespace demo --ignore-not-found
kubectl --context kube-triage-aws create namespace demo
kubectl --context kube-triage-aws apply -f scenarios/crashloop/manifest.yaml
```

About two minutes later, the agent logs `Alert queued for investigation`. When the investigation finishes, it logs `Notification sent` with `"notifier": "slack"`, and the report appears in the channel. Follow the log with `kubectl --context "$CONTEXT" --namespace kube-triage logs --follow deployment/kube-triage-agent`.

### Change or remove the webhook

To use a new webhook URL, replace the Secret and restart the agent, because the pod reads the Secret only when it starts:

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --context "$CONTEXT" --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin \
  --dry-run=client --output yaml | kubectl --context "$CONTEXT" replace -f -
kubectl --context "$CONTEXT" --namespace kube-triage rollout restart deployment/kube-triage-agent
```

kubectl prints `secret/kube-triage-agent replaced` and `deployment.apps/kube-triage-agent restarted`.

To turn Slack off, run the `helm upgrade` command with `--set-string config.notifiers=console --set-string existingSecret=` instead of the two values above, then delete the Secret with `kubectl --context "$CONTEXT" --namespace kube-triage delete secret kube-triage-agent`.

## What the Slack message contains

Each report becomes one message with a colored bar that shows the severity of the alert: red for `critical` and `error`, yellow for `warning`, blue for `info`, and gray for anything else, including `not provided`. The message contains:

| Part | Content |
| --- | --- |
| Header | `Triage: <alert name> on <namespace>/<pod>` |
| Fields | Severity, root cause category, confidence, and the container when the alert names one |
| Summary | What is failing and why, in one or two sentences |
| Probable root cause | The most probable root cause |
| Key evidence | Each fact with the evidence section it came from, such as `pod_logs` |
| Remediation steps | Numbered steps that fix the root cause |
| Suggested commands | kubectl commands in a code block, marked as not executed by the agent |
| Footer | Whether the model or the evidence fallback wrote the report, the model, the prompt version, the duration, the fingerprint of the alert, and the investigation ID |

Slack notifications on phones and in the sidebar show the first line, `Triage report: <alert name> on <namespace>/<pod>. <summary>`. All text is escaped, so content from logs or from the model cannot mention users or channels, and long sections are shortened to the limits of Slack. Every string in the report is also redacted before it is sent, as [architecture.md](architecture.md#redaction-and-limits) describes.

## Repeated alerts: deduplication and cooldown

Two mechanisms keep a persistent problem from flooding the channel.

**Alertmanager** groups the alerts of the triage route by alert name, namespace, and pod. It sends a new group after 10 seconds, sends changes to a group after 1 minute, and sends a group that keeps firing again every hour. [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml) sets these timers.

**The agent** remembers the fingerprint of every alert that it queued. Alertmanager computes the fingerprint from the labels of the alert, so the same alert on the same pod always has the same fingerprint. An alert whose fingerprint was queued within the cooldown is skipped with the log line `Alert skipped as a duplicate within the cooldown`, and no message is sent. The cooldown is 30 minutes by default.

Together, an incident that keeps firing produces one Slack message when it starts and at most one more per hour, when Alertmanager repeats it after the cooldown has passed. Resolved alerts are logged and never investigated, so they send no message.

| Situation | Result |
| --- | --- |
| The same alert arrives again within the cooldown | Skipped, no message |
| The same alert arrives after the cooldown | Investigated again, a new message |
| A crash loop replaces the pod, so the `pod` label changes | A new fingerprint, so a new investigation and a new message |
| The agent pod restarts | The fingerprints are forgotten, because they live in memory. The next alert is investigated. |
| An alert resolves | Logged and skipped, no message |

Change the cooldown with `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES` on your machine, or with `--set config.dedupCooldownMinutes=60` in a cluster. A value of `0` turns deduplication off, which is useful for testing: then every alert, including every hourly repeat, sends a message.

## Common errors

| Symptom | Fix |
| --- | --- |
| The agent exits with `Invalid server configuration: SLACK_WEBHOOK_URL is required for the slack notifier.` and the pod shows `CrashLoopBackOff` | The Secret is missing, has another key, or is not referenced. [Details](troubleshooting.md#slack_webhook_url-is-required) |
| The log shows `Notification failed` with `Slack answered with status 404: no_service` | The webhook was removed or the URL is wrong. Create a new webhook and replace the Secret. [Details](troubleshooting.md#slack-answers-with-an-error-status) |
| The log shows `Notification failed` with status 403 or 410, such as `invalid_token`, `action_prohibited`, or `channel_is_archived` | The app was removed, a workspace administrator restricted it, or the channel was archived. [Details](troubleshooting.md#slack-answers-with-an-error-status) |
| The log shows `Notification failed` with `the Slack request failed: ConnectTimeout` | The agent cannot reach `hooks.slack.com`. [Details](troubleshooting.md#the-agent-cannot-reach-slack) |
| The report appears in the log, but no `Notification sent` line for Slack follows | `NOTIFIERS` does not include `slack`. [Details](troubleshooting.md#no-slack-message-appears) |
| The agent exits with `Unknown notifier ... in NOTIFIERS` | A notifier name is misspelled. Use `console`, `slack`, or both, separated by a comma. |
| The agent still posts to the old channel after the Secret changed | Restart the agent, as [Change or remove the webhook](#change-or-remove-the-webhook) shows. |
