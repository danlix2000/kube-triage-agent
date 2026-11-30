#!/bin/sh
# Check the Terraform configuration of the AWS deployment with terraform fmt, terraform
# validate, the plan tests, tflint, and checkov. The tests mock the AWS provider, so no
# check needs AWS credentials or creates anything in AWS.
set -eu

. "$(dirname "$0")/lib.sh"

TERRAFORM_DIR="deploy/aws/terraform"
CHECKOV_VERSION="3.4.11"

for tool in terraform tflint uv
do
    if ! command -v "$tool" >/dev/null 2>&1
    then
        echo "${tool} is not installed. docs/development.md lists the tools that make terraform-check needs." >&2
        exit 1
    fi
done

echo "Checking the formatting with terraform fmt."
terraform fmt -check -recursive -diff "$TERRAFORM_DIR"

echo "Installing the modules and providers without a backend."
terraform -chdir="$TERRAFORM_DIR" init -backend=false -input=false >/dev/null

echo "Validating the configuration."
terraform -chdir="$TERRAFORM_DIR" validate

echo "Running the plan tests against a mocked AWS provider."
terraform -chdir="$TERRAFORM_DIR" test

echo "Linting with tflint."
tflint --chdir="$TERRAFORM_DIR" --init
tflint --chdir="$TERRAFORM_DIR"

echo "Scanning with checkov ${CHECKOV_VERSION}."
uvx "checkov@${CHECKOV_VERSION}" --directory "$TERRAFORM_DIR" --framework terraform --compact --quiet

echo "The Terraform configuration passed every check."
