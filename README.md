# kube-triage-agent

An AI agent that receives Prometheus Alertmanager alerts from a Kubernetes cluster, investigates them with strictly read-only tools, and delivers a root cause analysis to Slack or the console.

## Getting started

[docs/getting-started.md](docs/getting-started.md) explains how to create a local kind cluster with Prometheus, Alertmanager, Grafana, and the demo alert rules.

## License

kube-triage-agent is released under the [MIT License](LICENSE).
