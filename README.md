# kube-triage-agent

An AI agent that receives Prometheus Alertmanager alerts from a Kubernetes cluster, investigates them with strictly read-only tools, and delivers a root cause analysis to Slack or the console.

## Getting started

[docs/getting-started.md](docs/getting-started.md) explains how to create a local kind cluster with Prometheus, Alertmanager, Grafana, and the demo alert rules, and how to run the triage agent, the webhook server, and the agent in the cluster. [docs/agent.md](docs/agent.md) describes how the agent works, [docs/server.md](docs/server.md) describes the Alertmanager webhook server and its notifiers, [docs/deployment.md](docs/deployment.md) describes the container image and the Helm chart, [docs/aws-deployment.md](docs/aws-deployment.md) deploys the agent to Amazon EKS with Amazon Bedrock, [docs/llm-providers.md](docs/llm-providers.md) explains the model providers and Bedrock model access, and [docs/configuration.md](docs/configuration.md) lists all settings. [docs/troubleshooting.md](docs/troubleshooting.md) helps when the agent does not work as expected. [docs/releasing.md](docs/releasing.md) explains how a release is published.

## License

kube-triage-agent is released under the [MIT License](LICENSE).
