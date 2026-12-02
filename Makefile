.DEFAULT_GOAL := help

.PHONY: help install hooks lint format test coverage check-style chart-check terraform-check \
	prereqs cluster monitoring metrics-server chaos-install chaos-uninstall \
	prometheus alertmanager grafana clean \
	scenarios scenario scenario-reset eval run send-test-alert \
	image load deploy logs undeploy up rbac-check ollama-bridge \
	aws-prereqs aws-up aws-down

help: ## List every target with a short description
	@sh scripts/make_help.sh Makefile

install: ## Create the virtual environment and install all dependencies from uv.lock
	uv sync --locked --all-extras

hooks: ## Install the pre-commit git hooks
	uv run --locked pre-commit install

lint: ## Run the ruff linter, the ruff format check, and mypy
	uv run --locked ruff check .
	uv run --locked ruff format --check .
	uv run --locked mypy

format: ## Format the code and apply safe lint fixes with ruff
	uv run --locked ruff format .
	uv run --locked ruff check --fix .

test: ## Run the test suite with pytest
	uv run --locked pytest

coverage: ## Run the test suite with a coverage report in the terminal and in coverage.xml
	uv run --locked pytest --cov --cov-report=term --cov-report=xml

check-style: ## Check text files for forbidden dashes and semicolons
	uv run --locked python scripts/check_style.py

chart-check: ## Lint the Helm chart and validate its rendered manifests with kubeconform
	@sh scripts/chart_check.sh

terraform-check: ## Check the Terraform of the AWS deployment with fmt, validate, tests, tflint, and checkov
	@sh scripts/terraform_check.sh

prereqs: ## Check that docker, kind, kubectl, helm, and uv are installed
	@sh scripts/prereqs.sh

cluster: ## Create the kind cluster if it does not already exist
	@sh scripts/cluster.sh

monitoring: ## Install kube-prometheus-stack and the demo alert rules
	@sh scripts/monitoring.sh

metrics-server: ## Install metrics-server, which the hpa-maxed scenario needs
	@sh scripts/metrics_server.sh

chaos-install: ## Install Chaos Mesh, which the chaos scenarios need, into the kind cluster
	@sh scripts/chaos_mesh.sh install

chaos-uninstall: ## Delete every Chaos Mesh experiment, then remove Chaos Mesh and its CRDs
	@sh scripts/chaos_mesh.sh uninstall

prometheus: ## Port-forward Prometheus to http://localhost:9090
	@sh scripts/port_forward.sh prometheus

alertmanager: ## Port-forward Alertmanager to http://localhost:9093
	@sh scripts/port_forward.sh alertmanager

grafana: ## Port-forward Grafana to http://localhost:3000 and print the login
	@sh scripts/port_forward.sh grafana

clean: ## Delete the kind cluster
	@sh scripts/clean.sh

scenarios: ## List the failure scenarios with their expected alerts
	@sh scripts/scenarios.sh list

scenario: ## Apply one failure scenario, for example make scenario NAME=crashloop
	@sh scripts/scenarios.sh apply "$(NAME)"

scenario-reset: ## Delete the demo namespace and every scenario in it
	@sh scripts/scenarios.sh reset

eval: ## Evaluate the agent on the scenarios in the kind cluster, for example make eval ARGS="--model fake"
	@sh scripts/eval.sh $(ARGS)

run: ## Start the webhook server on http://localhost:8080
	uv run --locked kube-triage serve

send-test-alert: ## Post the sample alert to the local server, for example make send-test-alert POD=<pod>
	uv run --locked python scripts/send_test_alert.py --pod "$(POD)"

image: ## Build the agent container image kube-triage-agent:dev
	@sh scripts/agent.sh image

load: ## Load the agent image into the kind cluster
	@sh scripts/agent.sh load

deploy: ## Install or upgrade the agent in the kind cluster with Helm
	@sh scripts/agent.sh deploy

logs: ## Follow the reports and logs of the agent in the cluster
	@sh scripts/agent.sh logs

undeploy: ## Remove the agent and its namespace from the kind cluster
	@sh scripts/agent.sh undeploy

up: ## Create the cluster, install monitoring, and build, load, and deploy the agent
	@$(MAKE) --no-print-directory cluster
	@$(MAKE) --no-print-directory monitoring
	@$(MAKE) --no-print-directory image
	@$(MAKE) --no-print-directory load
	@$(MAKE) --no-print-directory deploy

rbac-check: ## Prove that the agent cannot read Secrets or change any resource
	@sh scripts/rbac_check.sh

ollama-bridge: ## Forward the kind network to Ollama on a Linux host, in the foreground
	@sh scripts/ollama_bridge.sh

aws-prereqs: ## Check the tools and the AWS credentials for the AWS deployment
	@sh scripts/aws.sh prereqs

aws-up: ## Create the EKS cluster with Terraform and deploy monitoring and the agent to it
	@sh scripts/aws.sh up

aws-down: ## Remove the Helm releases and the demo namespace, then destroy the EKS cluster
	@sh scripts/aws.sh down
