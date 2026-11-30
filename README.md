# kube-triage-agent

An AI agent that receives Prometheus Alertmanager alerts from a Kubernetes cluster, investigates them with strictly read-only tools, and delivers a root cause analysis to Slack or the console.

## Getting started

[docs/getting-started.md](docs/getting-started.md) explains how to create a local kind cluster with Prometheus, Alertmanager, Grafana, and the demo alert rules, and how to run the triage agent and the webhook server. [docs/agent.md](docs/agent.md) describes how the agent works, [docs/server.md](docs/server.md) describes the Alertmanager webhook server and its notifiers, and [docs/configuration.md](docs/configuration.md) lists all settings.

## License

kube-triage-agent is released under the [MIT License](LICENSE).
