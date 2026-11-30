# Contributing to kube-triage-agent

Thank you for your interest in contributing. This guide explains how to set up a development environment and what a pull request needs before it can be merged.

By participating in this project you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md). Report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md), never in a public issue.

## Prerequisites

- [Git](https://git-scm.com/)
- GNU Make, included with the Xcode Command Line Tools on macOS and available from the package manager on Linux
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which downloads Python 3.12 automatically if it is not installed
- [Helm](https://helm.sh/docs/intro/install/) and [kubeconform](https://github.com/yannh/kubeconform#installation) for `make chart-check`. The chart tests of `make test` are skipped without Helm.
- [Terraform](https://developer.hashicorp.com/terraform/install) 1.10 or later and [tflint](https://github.com/terraform-linters/tflint#installation) for `make terraform-check`, which runs checkov through uv.

## Development setup

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
make install
make hooks
```

`make install` creates a virtual environment in `.venv` and installs the project and its development dependencies from `uv.lock`. `make hooks` installs the pre-commit hooks, which run ruff, mypy, and the style check on every commit.

To run the agent against a local Kubernetes cluster with Prometheus and Alertmanager, follow [Path A](docs/path-a-kind-ollama.md). [docs/architecture.md](docs/architecture.md) describes how the code is organized.

Run `make` to list every available target. Run the CLI with:

```sh
uv run kube-triage --version
```

## Checks

Run these targets before opening a pull request:

| Target | Purpose |
| --- | --- |
| `make format` | Format the code and apply safe lint fixes with ruff |
| `make lint` | Run the ruff linter, the ruff format check, and mypy in strict mode |
| `make test` | Run the test suite with pytest |
| `make coverage` | Run the test suite with a coverage report, and fail below 90 percent coverage |
| `make check-style` | Check text files for forbidden dashes and semicolons |
| `make chart-check` | Lint the Helm chart and validate its rendered manifests with kubeconform |
| `make terraform-check` | Check the Terraform of the AWS deployment with `terraform fmt`, `terraform validate`, `terraform test`, tflint, and checkov |

## Continuous integration

GitHub Actions runs these workflows:

| Workflow | Runs on | Purpose |
| --- | --- | --- |
| [CI](.github/workflows/ci.yml) | Pull requests and pushes to `main` | Runs `make lint`, `make check-style`, `make coverage`, `make chart-check`, and `make terraform-check`, lints the Dockerfile with hadolint, and builds the image |
| [E2E](.github/workflows/e2e.yml) | Pull requests and pushes to `main` | Creates a kind cluster with a minimal monitoring stack, deploys the agent with the `fake` LLM provider, applies the crashloop scenario, and waits for the agent to log a completed investigation |
| [Release](.github/workflows/release.yml) | Tags of the form `vMAJOR.MINOR.PATCH` | Publishes the image, the Helm chart, and a GitHub Release, as [docs/releasing.md](docs/releasing.md) describes |

Every action is pinned to a full commit SHA, and every job requests only the permissions it needs. Dependabot proposes weekly updates of the Python dependencies, the actions, the base images in the Dockerfile, and the Terraform providers and modules.

## Engineering standards

- Target Python 3.12. Manage dependencies with uv and commit the updated `uv.lock` with every dependency change.
- Use current stable versions of tools, libraries, and GitHub Actions, and verify that a version exists before pinning it.
- Unit tests never call a real LLM, a real Kubernetes cluster, or a real external HTTP endpoint. Use fakes or mocks instead.
- The agent is strictly read-only against Kubernetes. It must never create, update, patch, or delete resources and must never read Secrets.
- All configuration comes from environment variables, and every variable is documented.

## Writing rules

These rules apply to code comments, docstrings, Markdown files, YAML and Helm comments, CLI help text, log messages, and commit messages. `make check-style` enforces the punctuation rules.

- Do not use the em dash or en dash characters. Use a comma, period, colon, or parentheses instead.
- Do not use the semicolon character in prose, comments, docstrings, or documentation. Write two sentences instead.
- In shell scripts, put `then`, `do`, and `else` on their own lines.
- Keep Makefile recipes to simple commands and move any logic into `scripts/`.
- Describe what the code does. Do not refer to development history, progress, or plans.
- Use a professional, concise, and neutral tone without emojis.
- Do not commit TODO, TBD, or placeholder text.

## Commit messages

Follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) with one of these types: `feat`, `fix`, `docs`, `test`, `ci`, `chore`, or `refactor`. Describe the change itself in the imperative mood, for example `docs: clarify installation instructions`.

## Pull requests

- Fork the repository and create a branch from `main`.
- Add or update tests for every behavior change.
- Update the documentation for any user facing or configuration change.
- Make sure `make lint`, `make test`, and `make check-style` pass.
- Open a pull request and complete the template.

## Issues

Use the bug report and feature request forms when opening an issue. Remove secrets, tokens, and other sensitive data from logs and alert payloads before posting them.
