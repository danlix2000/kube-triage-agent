# Slack notifications

The agent passes every report to the notifiers in `NOTIFIERS`. The `console` notifier, the default, prints the report to the log. The `slack` notifier posts it to a Slack channel through an incoming webhook.

Create the Slack app and the webhook once, then follow the section of your path:

| Path | Where the agent runs | Section |
| --- | --- | --- |
| [Path A](path-a-kind-ollama.md) | In the kind cluster | [Path A: the agent in the kind cluster](#path-a-the-agent-in-the-kind-cluster) |
| [Path B](path-b-kind-bedrock.md) | On your machine, started with `make run` | [Path B: the server on your machine](#path-b-the-server-on-your-machine) |
| [Path C](path-c-eks-bedrock.md) | In the EKS cluster | [Path C: the agent on EKS](#path-c-the-agent-on-eks) |
| [Path D](existing-cluster.md) | In your existing cluster | [Path D: the agent in an existing cluster](#path-d-the-agent-in-an-existing-cluster) |

## Create a Slack app and an incoming webhook

This applies to every path. An incoming webhook is a URL that posts messages to one channel. You need permission to install apps in the Slack workspace. In some workspaces, an administrator has to approve the app first.

Create a dedicated channel for the reports first, such as `#kube-triage-reports`, rather than posting to a channel that the whole workspace reads, such as `#general`. Reports contain pod names, log lines, and other details of your cluster, and alerts that keep firing post again. A dedicated channel lets you decide who sees them and lets everyone else mute them.

The app needs a bot user, one permission, the `incoming-webhook` bot scope, and incoming webhooks turned on. This manifest describes exactly that:

```yaml
display_information:
  name: kube-triage-agent
  description: Posts the triage reports of kube-triage-agent to a Slack channel.
features:
  bot_user:
    display_name: kube-triage-agent
oauth_config:
  scopes:
    bot:
      - incoming-webhook
settings:
  incoming_webhooks:
    incoming_webhooks_enabled: true
```

Create the app from the manifest and install it:

1. Open <https://api.slack.com/apps> and sign in to your workspace.
2. Choose **Create New App**, then **Paste a manifest**. Slack changes the layout of this page from time to time. If the labels differ, choose any option that creates an app from a manifest, such as **From a manifest**. The manifest works with each of them.
3. Pick your workspace, paste the manifest, choosing YAML if Slack asks for a format, review the summary, and choose **Create**.
4. Install the app to the workspace, with **Install App** in the menu on the left or the install button on the page of the app. Because of the `incoming-webhook` scope, Slack asks where the app should post. Select the dedicated channel and choose **Allow**.
5. Installing creates the first webhook for that channel automatically. Open **Incoming Webhooks** under **Features** in the menu on the left, and copy the URL from the **Webhook URL** column. It has the form `https://hooks.slack.com/services/T.../B.../...`.

You need **Add New Webhook** on the **Incoming Webhooks** page only to post to an additional channel, because each webhook posts to exactly one channel. It runs the same channel picker and adds a second URL.

Anyone with the URL can post to the channel, so treat it as a password. Do not commit it, paste it into an issue, or put it in a Helm values file. Do not share screenshots of the **Incoming Webhooks** page either, because it shows every webhook URL in full. If a URL leaks, remove that webhook on the **Incoming Webhooks** page, create a new one, and replace it in the agent as [Change or remove the webhook](#change-or-remove-the-webhook) shows.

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

Slack answers `ok`, and the message appears in the channel. Run the commands of your path in the same terminal, where `SLACK_WEBHOOK_URL` is set, and from the root of the repository.

In a cluster, the agent reads `SLACK_WEBHOOK_URL` from a Kubernetes Secret, and the Helm chart never takes the URL as a value. Every key of the Secret becomes an environment variable of the agent, so the key must be exactly `SLACK_WEBHOOK_URL`. The agent never reads Secrets through the Kubernetes API: the kubelet injects the value into the container when the pod starts. The commands below pass the URL through standard input, so it does not appear in the process list.

## Path A: the agent in the kind cluster

> **On Linux, keep `make ollama-bridge` running in a second terminal**, as [Path A](path-a-kind-ollama.md#start-the-ollama-bridge-on-linux) shows. Without the bridge, the agent cannot reach Ollama, and Slack receives a fallback report whose summary says that the agent could not connect to Ollama. macOS with Docker Desktop needs no bridge.

Store the webhook URL in a Secret in the namespace of the agent:

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --context kind-kube-triage --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin
```

kubectl prints `secret/kube-triage-agent created`. Enable the slack notifier by upgrading the release with two values: `existingSecret` names the Secret, and `config.notifiers` adds `slack`. `--reuse-values` keeps every other value of the release, such as the image and the model:

```sh
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent \
  --kube-context kind-kube-triage \
  --namespace kube-triage \
  --reuse-values \
  --set-string existingSecret=kube-triage-agent \
  --set-string 'config.notifiers=console\,slack' \
  --wait
```

Helm prints `Release "kube-triage-agent" has been upgraded.` and the notes of the chart. The backslash keeps Helm from reading the comma as a separator between two values. Check that the new pod uses both notifiers:

```sh
kubectl --context kind-kube-triage --namespace kube-triage logs deployment/kube-triage-agent | grep 'Investigation workers started'
```

The line contains `"notifiers": ["console", "slack"]`. `make deploy` and `make up` install the release with their own values and reset these two, so run the `helm upgrade` command again after either of them.

The upgrade started a new pod, which has not seen any alert. Alertmanager sends an alert that is already firing again only after an hour, so start a new incident, which creates a new pod and a new alert. `make scenario-reset` deletes the `demo` namespace with every scenario in it:

```sh
make scenario-reset
make scenario NAME=crashloop
make logs
```

About two minutes later, the agent logs `Alert queued for investigation`. When the investigation finishes, it logs `Notification sent` with `"notifier": "slack"`, and the report appears in the channel. With a local model on a CPU without a GPU, the investigation can take more than 10 minutes.

## Path B: the server on your machine

In Path B, the agent is the webhook server on your machine, which reads `NOTIFIERS` and `SLACK_WEBHOOK_URL` from the environment, so no Secret is involved. Start the server with Slack in the terminal where `SLACK_WEBHOOK_URL` is set. The `.env` file of Path B already selects Bedrock and the cluster:

```sh
export AWS_PROFILE=YOUR_AWS_PROFILE
export NOTIFIERS=console,slack
make run
```

Replace `YOUR_AWS_PROFILE` with the name of your AWS CLI profile, which `aws configure list-profiles` lists. The server logs `Investigation workers started` with `"notifiers": ["console", "slack"]`. If it exits with `Invalid server configuration`, `SLACK_WEBHOOK_URL` is not set in this terminal.

In a second terminal, apply a scenario and send a test alert for its pod:

```sh
make scenario NAME=crashloop
POD=$(kubectl --context kind-kube-triage --namespace demo get pods \
  --selector app.kubernetes.io/name=payments-api --output jsonpath='{.items[0].metadata.name}')
make send-test-alert POD="$POD"
```

`make send-test-alert` prints `202 Accepted`. After about 10 seconds, the server logs `Notification sent` with `"notifier": "slack"`, and the report appears in the channel.

## Path C: the agent on EKS

Store the webhook URL in a Secret in the namespace of the agent:

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --context kube-triage-aws --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin
```

kubectl prints `secret/kube-triage-agent created`. Enable the slack notifier by upgrading the release. `--reuse-values` keeps the image in ECR, the region, and the model that `make aws-up` set:

```sh
helm upgrade kube-triage-agent deploy/helm/kube-triage-agent \
  --kube-context kube-triage-aws \
  --namespace kube-triage \
  --reuse-values \
  --set-string existingSecret=kube-triage-agent \
  --set-string 'config.notifiers=console\,slack' \
  --wait
```

Helm prints `Release "kube-triage-agent" has been upgraded.` Check that the new pod uses both notifiers:

```sh
kubectl --context kube-triage-aws --namespace kube-triage logs deployment/kube-triage-agent | grep 'Investigation workers started'
```

The line contains `"notifiers": ["console", "slack"]`. `make aws-up` installs the release with its own values and resets these two, so run the `helm upgrade` command again after it.

Start a new incident, so that a new alert fires for the new pod of the agent. The first command deletes the `demo` namespace with every scenario in it:

```sh
kubectl --context kube-triage-aws delete namespace demo --ignore-not-found
kubectl --context kube-triage-aws create namespace demo
kubectl --context kube-triage-aws apply -f scenarios/crashloop/manifest.yaml
kubectl --context kube-triage-aws --namespace kube-triage logs --follow deployment/kube-triage-agent
```

About two minutes later, the agent logs `Alert queued for investigation`, and less than a minute after that `Notification sent` with `"notifier": "slack"`, and the report appears in the channel.

## Path D: the agent in an existing cluster

The commands run against the current context of kubectl, as in [Path D](existing-cluster.md#prerequisites). Store the webhook URL in a Secret in the namespace of the agent:

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin
```

kubectl prints `secret/kube-triage-agent created`. If the Secret already exists because it holds `ANTHROPIC_API_KEY`, the command fails with `already exists`. Replace the Secret with both keys instead, with `ANTHROPIC_API_KEY` loaded as [The Anthropic API](existing-cluster.md#the-anthropic-api) shows:

```sh
kubectl --namespace kube-triage create secret generic kube-triage-agent \
  --from-file=ANTHROPIC_API_KEY=<(printf '%s' "$ANTHROPIC_API_KEY") \
  --from-file=SLACK_WEBHOOK_URL=<(printf '%s' "$SLACK_WEBHOOK_URL") \
  --dry-run=client --output yaml | kubectl replace -f -
```

In Path D, your values file holds the configuration of the agent, so enable Slack there rather than with `--reuse-values`. Set these two values in `my-values.yaml`:

```yaml
existingSecret: kube-triage-agent
config:
  notifiers: console,slack
```

Then apply the values file:

```sh
helm upgrade --install kube-triage-agent deploy/helm/kube-triage-agent \
  --namespace kube-triage \
  --values my-values.yaml \
  --wait
kubectl --namespace kube-triage logs deployment/kube-triage-agent | grep 'Investigation workers started'
```

The log line contains `"notifiers": ["console", "slack"]`. Confirm the whole flow with [the test alert of Path D](existing-cluster.md#send-a-test-alert). When its investigation finishes, the agent logs `Notification sent` with `"notifier": "slack"`, and the report appears in the channel.

## Change or remove the webhook

A pod reads the Secret only when it starts, so a new webhook URL needs a new Secret and a restart of the agent. To turn Slack off, remove `slack` from the notifiers and delete the Secret.

### Paths A, C, and D

Set the context of your path, load the new URL as [Create a Slack app and an incoming webhook](#create-a-slack-app-and-an-incoming-webhook) shows, and replace the Secret:

| Path | Command |
| --- | --- |
| A | `CONTEXT=kind-kube-triage` |
| C | `CONTEXT=kube-triage-aws` |
| D | `CONTEXT=$(kubectl config current-context)` |

```sh
printf '%s' "$SLACK_WEBHOOK_URL" | kubectl --context "$CONTEXT" --namespace kube-triage \
  create secret generic kube-triage-agent --from-file=SLACK_WEBHOOK_URL=/dev/stdin \
  --dry-run=client --output yaml | kubectl --context "$CONTEXT" replace -f -
kubectl --context "$CONTEXT" --namespace kube-triage rollout restart deployment/kube-triage-agent
```

kubectl prints `secret/kube-triage-agent replaced` and `deployment.apps/kube-triage-agent restarted`. In Path D, use the two-key command of [Path D](#path-d-the-agent-in-an-existing-cluster) instead if the Secret also holds `ANTHROPIC_API_KEY`.

To turn Slack off in Paths A and C, run the `helm upgrade` command of your path with `--set-string config.notifiers=console --set-string existingSecret=` in place of its two values. In Path D, set `config.notifiers` back to `console` and `existingSecret` to `""` in `my-values.yaml` and run `helm upgrade --install` again. Then delete the Secret, unless it also holds another key:

```sh
kubectl --context "$CONTEXT" --namespace kube-triage delete secret kube-triage-agent
```

### Path B

Stop the server with Ctrl+C, load the new URL into the same terminal, and start the server again with `make run`. To turn Slack off, run `export NOTIFIERS=console` before `make run`.

## What the Slack message contains

This section describes the format. The repository contains no recorded Slack message, and the [recorded reports](validation.md#recorded-reports) are console output.

The format is the same on every path. Each report becomes one message with a coloured bar that shows the severity of the alert: red for `critical` and `error`, yellow for `warning`, blue for `info`, and grey for anything else, including `not provided`. The message contains:

| Part | Content |
| --- | --- |
| Header | `Triage: <alert name> on <namespace>/<pod>`, or another object, such as `Job demo/invoice-export` |
| Fields | Severity, root cause category, confidence, and the container when the alert is about a pod and names one |
| Summary | What is failing and why, in one or two sentences |
| Probable root cause | The most probable root cause |
| Key evidence | Each fact with the evidence section it came from, such as `pod_logs` |
| Remediation steps | Numbered steps that fix the root cause |
| Suggested commands | The commands in a code block, without their descriptions, marked as not executed by the agent |
| Footer | Whether the model or the evidence fallback wrote the report, the model, the prompt version, the duration, the fingerprint of the alert, and the investigation ID |

Slack notifications on phones and in the sidebar show the first line, `Triage report: <alert name> on <namespace>/<pod>. <summary>`. All text is escaped, so content from logs or from the model cannot mention users or channels, and long sections are shortened to the limits of Slack. Every string in the report is also redacted before it is sent, as [architecture.md](architecture.md#redaction-and-evidence-size-limits) describes. Redaction recognises known secret formats only, so limit who can read the channel.

## Delivery failures

The `slack` notifier sends each report once, with a timeout of 10 seconds. Only the HTTP status `200` counts as delivered. When the delivery fails, the agent logs `Notification failed` with the reason and continues:

- **No second attempt.** The agent does not send the report again. The alert still counts as investigated, so it is skipped as a duplicate until the cooldown ends.
- **Keep the console notifier.** With `console,slack`, the report remains in the log of the agent. With `slack` alone, a report whose delivery fails is lost.
- **Watch the log.** No metric counts failed deliveries, so search the log for `Notification failed`.

## Repeated alerts: deduplication and cooldown

Two mechanisms keep a persistent problem from flooding the channel.

**Alertmanager** groups the alerts of the triage route by alert name, namespace, and pod. It sends a new group after 10 seconds, sends changes to a group after 1 minute, and sends a group that keeps firing again after its repeat interval.

**The agent** remembers the fingerprint of every alert that it queued. Alertmanager computes the fingerprint from the labels of the alert, so the same alert on the same pod always has the same fingerprint. An alert whose fingerprint was queued within the cooldown is skipped with the log line `Alert skipped as a duplicate within the cooldown`, and no message is sent. The cooldown is 30 minutes by default.

Together, an incident that keeps firing produces one Slack message when it starts and at most one more per repeat interval, when Alertmanager repeats it after the cooldown has passed. Resolved alerts are logged and never investigated, so they send no message.

| Situation | Result |
| --- | --- |
| The same alert arrives again within the cooldown | Skipped, no message |
| The same alert arrives after the cooldown | Investigated again, a new message |
| A new pod replaces the failing one, for example after a rollout, so the `pod` label changes | A new fingerprint, so a new investigation and a new message |
| The agent restarts | The fingerprints are forgotten, because they live in memory. The next alert is investigated. |
| An alert resolves | Logged and skipped, no message |

The repeat interval and the cooldown are set in a different place on each path. A cooldown of `0` turns deduplication off, which is useful for testing: then every alert, including every repeat, sends a message.

| Path | Repeat interval | Change the cooldown |
| --- | --- | --- |
| A | 1 hour, set in [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml) | `helm upgrade kube-triage-agent deploy/helm/kube-triage-agent --kube-context kind-kube-triage --namespace kube-triage --reuse-values --set config.dedupCooldownMinutes=60 --wait` |
| B | None. Alerts come from `make send-test-alert`, and sending the same alert twice within the cooldown returns `duplicate`. | `export KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES=60` before `make run` |
| C | 1 hour, set in [deploy/monitoring/values.yaml](../deploy/monitoring/values.yaml) | The `helm upgrade` command of Path A with `--kube-context kube-triage-aws` |
| D | `alertmanagerConfig.repeatInterval`, 1 hour by default and 4 hours in the example values | `config.dedupCooldownMinutes` in `my-values.yaml`, then `helm upgrade --install` |

## Common errors

| Symptom | Fix |
| --- | --- |
| The agent exits with `Invalid server configuration: SLACK_WEBHOOK_URL is required for the slack notifier.` In Paths A, C, and D, the pod shows `CrashLoopBackOff`. | In Path B, export `SLACK_WEBHOOK_URL` in the terminal of `make run`. Otherwise, the Secret is missing, has another key, or is not referenced. [Details](troubleshooting.md#slack_webhook_url-is-required) |
| The log shows `Notification failed` with `Slack answered with status 404: no_service` | The webhook was removed or the URL is wrong. Create a new webhook and replace the Secret. [Details](troubleshooting.md#slack-answers-with-an-error-status) |
| The log shows `Notification failed` with status 403 or 410, such as `invalid_token`, `action_prohibited`, or `channel_is_archived` | The app was removed, a workspace administrator restricted it, or the channel was archived. [Details](troubleshooting.md#slack-answers-with-an-error-status) |
| The log shows `Notification failed` with `the Slack request failed: ConnectTimeout` | The agent cannot reach `hooks.slack.com`. [Details](troubleshooting.md#the-agent-cannot-reach-slack) |
| The report appears in the log, but no `Notification sent` line for Slack follows | `NOTIFIERS` does not include `slack`. [Details](troubleshooting.md#no-slack-message-appears) |
| The agent exits with `Unknown notifier ... in NOTIFIERS` | A notifier name is misspelled. Use `console`, `slack`, or both, separated by a comma. |
| The agent still posts to the old channel after the Secret changed | Restart the agent, as [Change or remove the webhook](#change-or-remove-the-webhook) shows. |
