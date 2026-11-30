# Webhook server

`kube-triage serve` runs an HTTP server that receives alerts from the Alertmanager webhook receiver, investigates each firing alert with the [triage agent](agent.md), and sends the report to the configured notifiers.

```sh
make run
```

The server listens on `http://127.0.0.1:8080` by default. Set `KUBE_TRIAGE_SERVER_HOST=0.0.0.0` to accept connections from other hosts. The container image and the Helm chart do that, as [deployment.md](deployment.md) describes.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `POST /webhook/alertmanager` | Receives an Alertmanager webhook payload. Answers `202 Accepted` at once and investigates in the background. |
| `GET /healthz` | Liveness probe. Answers `200` while the process serves requests. |
| `GET /readyz` | Readiness probe. Answers `200` while the investigation workers run and `503` otherwise. |
| `GET /metrics` | Prometheus metrics in the text exposition format. |

## Alert handling

The webhook validates the payload against the Alertmanager webhook format, version 4. A payload with a missing field, an unknown alert status, an alert without an `alertname` label, or an invalid timestamp is rejected with `422` and none of its alerts are processed. A valid payload gets a `202` response that states what happened to each alert:

```json
{
  "alerts": [
    {
      "alert_name": "ContainerCrashLooping",
      "fingerprint": "d0f1f352d918a6d4",
      "outcome": "queued",
      "investigation_id": "5b0e0c4f2d9a4a3f9c1e7d2b8a6f4c3e"
    }
  ]
}
```

| Outcome | Meaning |
| --- | --- |
| `queued` | The alert waits for a free worker. Its investigation ID appears on every log line of the investigation and in the report. |
| `resolved` | The alert is resolved. It is logged and skipped. |
| `duplicate` | An alert with the same fingerprint was queued within the cooldown. It is skipped, so that a flapping alert, or an alert that Alertmanager sends again, is investigated only once. |
| `queue_full` | 100 alerts already wait for a worker. The alert is dropped and not remembered, so it is queued when Alertmanager sends it again. |

The fingerprint is the one that Alertmanager assigns to the label set of the alert. The cooldown is set with `KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES` and defaults to 30 minutes. A value of 0 turns deduplication off.

At most `KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS` investigations run at the same time, 2 by default. Further alerts wait in the queue. A local model on a CPU serves one request at a time, so a higher limit mostly helps with hosted models.

When the server stops, it does not wait for running investigations, which can take many minutes on a local model. Those investigations and any queued alerts are dropped, and the log states how many.

## Authentication

When `WEBHOOK_TOKEN` is set, the webhook endpoint requires the header `Authorization: Bearer <token>` and answers `401` without it. The probes and the metrics need no token. Configure Alertmanager to send the token:

```yaml
receivers:
  - name: triage-agent
    webhook_configs:
      - url: http://kube-triage-agent.kube-triage.svc.cluster.local:8080/webhook/alertmanager
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials_file: /etc/alertmanager/secrets/kube-triage-webhook/token
```

## Notifiers

`NOTIFIERS` is a comma separated list of the notifiers that receive each report, `console` by default.

| Notifier | Output | Settings |
| --- | --- | --- |
| `console` | The plain text report on stdout | None |
| `slack` | A Slack message with a bar in the severity color: red for `critical`, yellow for `warning`, blue for `info`, and gray otherwise. It shows the severity, category, confidence, summary, probable root cause, key evidence, remediation steps, and the suggested commands in a code block. | `SLACK_WEBHOOK_URL`, the URL of a Slack [incoming webhook](https://api.slack.com/messaging/webhooks) |

A failed notification is logged and does not stop the other notifiers. Text in Slack messages is escaped, so that log lines or model output cannot mention users or channels.

To add a notifier, subclass `Notifier` in `src/kube_triage_agent/notify/`, set its `name`, implement `from_settings` and `send`, and add the class to `NOTIFIER_CLASSES` in `src/kube_triage_agent/notify/__init__.py`. Read any settings of the new notifier in `NotifierSettings` and document them in [configuration.md](configuration.md).

## Logging

The server writes one JSON object per line to stderr, while the console notifier writes reports to stdout. Every line has the fields `time`, `level`, `logger`, `message`, and `investigation_id`, plus fields specific to the message, such as `alert_name` and `fingerprint`. The investigation ID is set on every line that an investigation writes, including the lines of the agent and of its LLM requests. Lines outside an investigation, such as the startup and request lines, have `null`. Messages are redacted before they are written.

```json
{"time": "2026-11-30T13:05:12.418+00:00", "level": "info", "logger": "kube_triage_agent.server", "message": "Investigation completed", "investigation_id": "5b0e0c4f2d9a4a3f9c1e7d2b8a6f4c3e", "alert_name": "ContainerCrashLooping", "target": "demo/payments-api-7fd767d755-fxhq5", "fingerprint": "d0f1f352d918a6d4", "root_cause_category": "missing_config", "confidence": "high", "generated_by": "llm", "stop_reason": "model_finished", "duration_seconds": 41.7}
```

## Metrics

| Metric | Type | Labels | Description |
| --- | --- | --- | --- |
| `kube_triage_alerts_received_total` | Counter | `outcome` | Alerts received, by the outcomes above |
| `kube_triage_investigations_total` | Counter | `result` | Investigations that `completed` with a report or `failed` with an error |
| `kube_triage_investigation_duration_seconds` | Histogram | | Duration of each investigation, including the model requests |
| `kube_triage_llm_tokens_total` | Counter | `type` | `input` and `output` tokens, counted when the provider reports them |

Ollama, Anthropic, Bedrock, and OpenAI report token counts. Some other OpenAI compatible servers do not, and their tokens are not counted. An investigation that fell back to the evidence-based report still counts as completed. Its report states `generated_by: fallback`.

## Send a test alert

`make send-test-alert` posts [tests/fixtures/alertmanager-firing.json](../tests/fixtures/alertmanager-firing.json), a `ContainerCrashLooping` alert as Alertmanager sends it, to the local server. It sends `WEBHOOK_TOKEN` when the variable is set in the environment or in `.env`. Pod names end in a random suffix, so pass the name of a running pod to investigate it:

```sh
make send-test-alert POD=payments-api-7fd767d755-fxhq5
```

The script gives the alert the fingerprint that Alertmanager would compute for that pod. Sending the same alert again within the cooldown returns the outcome `duplicate`.
