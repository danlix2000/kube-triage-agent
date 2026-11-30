# Prerequisites

This page has the install commands for every tool that the guides use, for Linux and macOS. Each guide, [Path A](path-a-kind-ollama.md), [Path B](path-b-kind-bedrock.md), [Path C](path-c-eks-bedrock.md), and [Path D](existing-cluster.md), lists the tools it needs and links to the sections below. Install only those.

| Tool | Path A | Path B | Path C | Path D | Minimum version |
| --- | --- | --- | --- | --- | --- |
| [Git and GNU Make](#git-and-gnu-make) | yes | yes | yes | yes | any |
| [Docker](#docker) | yes | yes | yes | to build the image | any current release |
| [kind](#kind) | yes | yes | | | 0.33.0 |
| [kubectl](#kubectl) | yes | yes | yes | yes | 1.36 |
| [Helm](#helm) | yes | yes | yes | yes | 3.8 |
| [uv](#uv) | yes | yes | | | any current release |
| [Ollama](#ollama) | yes | | | | any current release |
| [socat](#socat) | Linux only | | | | any |
| [AWS CLI v2](#aws-cli-v2) | | yes | yes | for Bedrock | 2.27.42 |
| [Terraform](#terraform) | | | yes | | 1.10 |

The Linux commands work on any distribution unless a section names one. The macOS commands use [Homebrew](https://brew.sh). Install it first if `brew --version` fails:

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

## Git and GNU Make

Linux, on Debian and Ubuntu:

```sh
sudo apt update
sudo apt install git make curl unzip
```

Linux, on Fedora and RHEL:

```sh
sudo dnf install git make curl unzip
```

macOS, which installs Git and Make with the Xcode Command Line Tools:

```sh
xcode-select --install
```

## Docker

Linux: Docker's convenience script installs Docker Engine on Ubuntu, Debian, Fedora, and RHEL. For other distributions, follow [Install Docker Engine](https://docs.docker.com/engine/install/). Then add your user to the `docker` group, so that kind and make can use Docker without sudo:

```sh
curl -fsSL https://get.docker.com | sh
sudo usermod --append --groups docker "$USER"
```

Log out and log in again for the group change to apply. Check that Docker runs:

```sh
docker run --rm hello-world
```

macOS: install Docker Desktop, then open it once from the Applications folder and accept its terms:

```sh
brew install --cask docker-desktop
```

The local cluster with the monitoring stack uses about 3.5 GB of memory. On macOS, give Docker Desktop at least 2 CPUs and 6 GB of memory under **Settings**, **Resources**. Docker Engine on Linux uses the memory of the host directly.

## kind

Linux, for x86_64 and arm64:

```sh
ARCH=$(uname -m | sed -e 's/x86_64/amd64/' -e 's/aarch64/arm64/')
curl -fsSLo kind "https://kind.sigs.k8s.io/dl/v0.33.0/kind-linux-${ARCH}"
sudo install -m 0755 kind /usr/local/bin/kind
rm kind
```

macOS:

```sh
brew install kind
```

Check with `kind version`, which prints `kind v0.33.0` or later.

## kubectl

Linux, for x86_64 and arm64:

```sh
ARCH=$(uname -m | sed -e 's/x86_64/amd64/' -e 's/aarch64/arm64/')
curl -fsSLO "https://dl.k8s.io/release/$(curl -fsSL https://dl.k8s.io/release/stable.txt)/bin/linux/${ARCH}/kubectl"
sudo install -m 0755 kubectl /usr/local/bin/kubectl
rm kubectl
```

macOS:

```sh
brew install kubernetes-cli
```

Check with `kubectl version --client`.

## Helm

Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-4 | bash
```

macOS:

```sh
brew install helm
```

Check with `helm version`. Helm 3.8 and later can install charts from OCI registries, which the monitoring stack needs.

## uv

uv manages the Python environment and downloads Python 3.12 when it is missing. Linux and macOS:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal afterwards, so that `uv` is on your `PATH`. On macOS, `brew install uv` works too. Check with `uv --version`.

## Ollama

Ollama runs the local model of Path A. Linux, which also starts Ollama as a systemd service:

```sh
curl -fsSL https://ollama.com/install.sh | sh
```

macOS, which installs Ollama and starts it as a background service:

```sh
brew install ollama
brew services start ollama
```

Check that Ollama answers:

```sh
curl http://127.0.0.1:11434/api/version
```

It prints a version, such as `{"version":"0.40.19"}`. The default model needs about 6 GB of memory and the smaller model about 3 GB, in addition to the cluster, so a machine with 16 GB of memory is recommended for Path A.

## socat

Path A uses socat on Linux to let the cluster reach Ollama without exposing Ollama on your network, as [Path A](path-a-kind-ollama.md#start-the-ollama-bridge-on-linux) explains. macOS with Docker Desktop does not need it.

Linux, on Debian and Ubuntu:

```sh
sudo apt install socat
```

Linux, on Fedora and RHEL:

```sh
sudo dnf install socat
```

## AWS CLI v2

Linux, for x86_64 and arm64:

```sh
curl -fsSLo awscliv2.zip "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip"
unzip -q awscliv2.zip
sudo ./aws/install
rm -rf awscliv2.zip aws
```

To upgrade an existing installation, run `sudo ./aws/install --update` instead of `sudo ./aws/install`.

macOS:

```sh
brew install awscli
```

Check with `aws --version`, which must print `aws-cli/2.27.42` or later. [llm-providers.md](llm-providers.md#aws-credentials) explains how to sign in.

## Terraform

Linux, on Debian, Ubuntu, and distributions based on them, from the HashiCorp repository:

```sh
curl -fsSL https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(grep -oP '(?<=UBUNTU_CODENAME=).*' /etc/os-release || lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/hashicorp.list
sudo apt update
sudo apt install terraform
```

For other distributions, follow [Install Terraform](https://developer.hashicorp.com/terraform/install).

macOS:

```sh
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
```

Check with `terraform version`, which must print `v1.10` or later.
