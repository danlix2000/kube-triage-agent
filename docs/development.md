# Development

This page describes the development setup, the checks that CI runs, and how to cut a release. [architecture.md](architecture.md) describes how the code is organised.

## Setup

The checks need Git, GNU Make, and uv, which [prerequisites.md](prerequisites.md) shows how to install. `make chart-check` also needs Helm and [kubeconform](https://github.com/yannh/kubeconform#installation), and `make terraform-check` needs Terraform 1.10 or later and [tflint](https://github.com/terraform-linters/tflint#installation). The chart tests of `make test` are skipped without Helm.

```sh
git clone https://github.com/danlix2000/kube-triage-agent.git
cd kube-triage-agent
make install
make hooks
```

`make install` creates a virtual environment in `.venv` and installs the project and its development dependencies from `uv.lock`. `make hooks` installs the pre-commit hooks, which run ruff, mypy, and the style check on every commit. Run `make` to list every target, and run the CLI with `uv run kube-triage --help`.

## Checks

| Target | Purpose |
| --- | --- |
| `make format` | Format the code and apply safe lint fixes with ruff |
| `make lint` | Run the ruff linter, the ruff format check, and mypy in strict mode |
| `make test` | Run the test suite with pytest. Unit tests never call a real model, cluster, or external endpoint. On Linux, the test process is limited to 2 GiB of address space, so a test that allocates without bound fails with `MemoryError` instead of exhausting the memory of the machine. |
| `make coverage` | Run the test suite with a coverage report, and fail below 90% coverage |
| `make check-style` | Check text files for forbidden dashes and semicolons |
| `make chart-check` | Lint the Helm chart and validate its rendered manifests with kubeconform |
| `make terraform-check` | Check the Terraform of the AWS deployment with `terraform fmt`, `terraform validate`, `terraform test`, tflint, and checkov |

## Continuous integration

| Workflow | Runs on | Purpose |
| --- | --- | --- |
| [CI](../.github/workflows/ci.yml) | Pull requests and pushes to `main` | Runs `make lint`, `make check-style`, `make coverage`, `make chart-check`, and `make terraform-check`, lints the Dockerfile with hadolint, and builds the image |
| [E2E](../.github/workflows/e2e.yml) | Pull requests and pushes to `main` | Creates a kind cluster with a minimal monitoring stack, deploys the agent with the `fake` LLM provider, applies the crashloop scenario, and waits for the agent to log a completed investigation. A second job creates a kind cluster and runs `make eval` with the `fake` provider on the `crashloop` and `job-failure` scenarios, which checks the evaluation harness end to end. |
| [Release](../.github/workflows/release.yml) | Tags of the form `vMAJOR.MINOR.PATCH` | Publishes the image, the Helm chart, and a GitHub Release, as [Cutting a release](#cutting-a-release) describes |

Every action is pinned to a full commit SHA, and every job requests only the permissions it needs. Dependabot proposes weekly updates of the Python dependencies, the actions, the base images in the Dockerfile, and the Terraform providers and modules. Dependabot updates the uv image in the Dockerfile but not the `version` input of the setup-uv steps in the workflows, so a test in `make test` fails until both name the same uv version.

## Evaluation

`make eval` measures how well a model diagnoses the scenarios on the kind cluster. It is not part of the checks, because it needs a cluster and, for a real model, a model endpoint. The chaos scenarios also need Chaos Mesh, which `make chaos-install` installs and `make chaos-uninstall` removes. [evaluation.md](evaluation.md) describes how to run it and how to read the results, and [validation.md](validation.md) separates the preserved results from the simulated tests in CI.

## Cutting a release

The release workflow runs when a tag of the form `vMAJOR.MINOR.PATCH` is pushed. The tag must match `version` in [pyproject.toml](../pyproject.toml) and `version` and `appVersion` in [Chart.yaml](../deploy/helm/kube-triage-agent/Chart.yaml), or the workflow stops before it publishes anything. Set all three to the new version, run `uv lock`, merge the change into `main`, and check the versions against the tag:

```sh
sh scripts/check_release.sh v0.2.0
```

Then tag the commit on `main` and push the tag:

```sh
git switch main
git pull
git tag v0.2.0
git push origin v0.2.0
```

The workflow runs the checks of the CI workflow, builds the image for `linux/amd64` and `linux/arm64` with provenance and SBOM attestations, pushes it to `ghcr.io/danlix2000/kube-triage-agent` with the tags `0.2.0`, `0.2`, and `latest`, pushes the chart to `oci://ghcr.io/danlix2000/charts/kube-triage-agent`, and creates the GitHub Release with generated notes and the chart archive.

The GitHub Container Registry creates the `kube-triage-agent` and `charts/kube-triage-agent` packages as private on the first release. Make both public in their package settings, so that clusters can pull the image and users can install the chart without credentials.
