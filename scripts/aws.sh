#!/bin/sh
# Create the EKS cluster of docs/aws-deployment.md with Terraform, deploy the monitoring
# stack and the agent to it, and destroy everything again.
set -eu

. "$(dirname "$0")/lib.sh"

TERRAFORM_DIR="deploy/aws/terraform"
AWS_CONTEXT="kube-triage-aws"
AWS_VALUES="${AGENT_CHART}/values-aws.yaml"
# The instance types of the Spot node group are all x86_64.
NODE_PLATFORM="linux/amd64"

# require_tools TOOL...: print whether each tool is installed, and fail if one is missing.
require_tools() {
    missing=0
    for tool in "$@"
    do
        if command -v "$tool" >/dev/null 2>&1
        then
            printf '  %-10s found\n' "$tool"
        else
            printf '  %-10s missing, see the prerequisites in docs/aws-deployment.md\n' "$tool"
            missing=1
        fi
    done
    if [ "$missing" -ne 0 ]
    then
        exit 1
    fi
}

check_credentials() {
    if ! identity=$(aws sts get-caller-identity --query '[Account, Arn]' --output text 2>&1)
    then
        echo "The AWS credentials are not valid: ${identity}" >&2
        echo "Configure them with aws configure or aws sso login, as docs/aws-deployment.md describes." >&2
        exit 1
    fi
    echo "AWS account and identity: ${identity}"
}

prereqs() {
    echo "Checking the prerequisites of the AWS deployment:"
    require_tools aws terraform kubectl helm docker
    if ! docker info >/dev/null 2>&1
    then
        echo "The Docker daemon is not reachable. Start Docker and try again." >&2
        exit 1
    fi
    check_credentials
    echo "All prerequisites of the AWS deployment are met."
}

terraform_output() {
    terraform -chdir="$TERRAFORM_DIR" output -raw "$1"
}

# Print a tag that is new for every build, because the ECR repository has immutable tags.
image_tag() {
    version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)
    revision=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
    echo "${version}-${revision}-$(date -u +%Y%m%d%H%M%S)"
}

# Report whether EKS Pod Identity injected AWS credentials into the agent pod.
check_pod_identity() {
    uri=$(kubectl --context "$AWS_CONTEXT" --namespace "$AGENT_NAMESPACE" get pods \
        --selector "app.kubernetes.io/instance=${AGENT_RELEASE}" \
        --output 'jsonpath={.items[0].spec.containers[0].env[?(@.name=="AWS_CONTAINER_CREDENTIALS_FULL_URI")].value}')
    if [ -n "$uri" ]
    then
        echo "The agent receives AWS credentials from EKS Pod Identity."
    else
        echo "Warning: the agent pod has no EKS Pod Identity credentials. See docs/aws-deployment.md." >&2
    fi
}

up() {
    prereqs
    if [ ! -f "${TERRAFORM_DIR}/terraform.tfvars" ] && [ -z "${TF_VAR_allowed_cidrs:-}" ]
    then
        echo "Copy ${TERRAFORM_DIR}/terraform.tfvars.example to terraform.tfvars and set allowed_cidrs first." >&2
        exit 1
    fi

    echo "Creating the AWS resources with Terraform. Review the plan, then type yes to apply it."
    terraform -chdir="$TERRAFORM_DIR" init -input=false
    terraform -chdir="$TERRAFORM_DIR" apply

    region=$(terraform_output region)
    cluster=$(terraform_output cluster_name)
    repository=$(terraform_output ecr_repository_url)
    model=$(terraform_output bedrock_model)

    echo "Adding the cluster ${cluster} to the kubeconfig as the context ${AWS_CONTEXT}."
    aws eks update-kubeconfig --region "$region" --name "$cluster" --alias "$AWS_CONTEXT"
    kubectl --context "$AWS_CONTEXT" wait node --all --for=condition=Ready --timeout=10m
    kubectl --context "$AWS_CONTEXT" get nodes --label-columns node.kubernetes.io/instance-type,eks.amazonaws.com/capacityType

    tag=$(image_tag)
    echo "Building the agent image for ${NODE_PLATFORM} and pushing it to ${repository}:${tag}."
    aws ecr get-login-password --region "$region" \
        | docker login --username AWS --password-stdin "${repository%%/*}"
    AGENT_IMAGE="${repository}:${tag}" AGENT_PLATFORM="$NODE_PLATFORM" sh scripts/agent.sh image
    docker push "${repository}:${tag}"

    install_monitoring "$AWS_CONTEXT"

    echo "Installing the agent with ${AWS_VALUES} and the model ${model} in ${region}."
    helm upgrade --install "$AGENT_RELEASE" "$AGENT_CHART" \
        --kube-context "$AWS_CONTEXT" \
        --namespace "$AGENT_NAMESPACE" \
        --create-namespace \
        --values "$AWS_VALUES" \
        --set-string "image.repository=${repository}" \
        --set-string "image.tag=${tag}" \
        --set-string "llm.region=${region}" \
        --set-string "llm.model=${model}" \
        --wait \
        --timeout 5m
    kubectl --context "$AWS_CONTEXT" --namespace "$AGENT_NAMESPACE" get pods
    check_pod_identity

    echo
    echo "The agent runs on EKS. docs/aws-deployment.md explains how to run the scenarios."
    echo "Follow the agent with:"
    echo "  kubectl --context ${AWS_CONTEXT} --namespace ${AGENT_NAMESPACE} logs --follow deployment/${AGENT_RELEASE}"
    echo "Remove everything with: make aws-down"
}

# Remove the context, cluster, and user entries that aws eks update-kubeconfig added.
remove_kubeconfig_entries() {
    if ! kubectl config get-contexts "$AWS_CONTEXT" >/dev/null 2>&1
    then
        return
    fi
    cluster_entry=$(kubectl config view \
        --output "jsonpath={.contexts[?(@.name==\"${AWS_CONTEXT}\")].context.cluster}")
    user_entry=$(kubectl config view \
        --output "jsonpath={.contexts[?(@.name==\"${AWS_CONTEXT}\")].context.user}")
    kubectl config delete-context "$AWS_CONTEXT"
    if [ -n "$cluster_entry" ]
    then
        kubectl config delete-cluster "$cluster_entry"
    fi
    if [ -n "$user_entry" ]
    then
        kubectl config delete-user "$user_entry"
    fi
}

down() {
    echo "Checking the prerequisites of the AWS teardown:"
    require_tools aws terraform kubectl helm
    check_credentials

    # Resources that Kubernetes creates in AWS, such as load balancers or volumes, would
    # block the deletion of the VPC. Removing every release and the scenarios first
    # deletes them while the cluster still runs.
    if kubectl config get-contexts "$AWS_CONTEXT" >/dev/null 2>&1 \
        && kubectl --context "$AWS_CONTEXT" get namespace kube-system --request-timeout=20s >/dev/null 2>&1
    then
        releases=$(helm list --kube-context "$AWS_CONTEXT" --all-namespaces --no-headers)
        echo "$releases" | while read -r release namespace _
        do
            if [ -n "$release" ]
            then
                echo "Uninstalling the Helm release ${namespace}/${release}."
                helm uninstall "$release" --kube-context "$AWS_CONTEXT" --namespace "$namespace" \
                    --wait --timeout 5m
            fi
        done
        echo "Deleting the ${DEMO_NAMESPACE} namespace."
        kubectl --context "$AWS_CONTEXT" delete namespace "$DEMO_NAMESPACE" \
            --ignore-not-found --wait=true --timeout=5m
    else
        echo "The context ${AWS_CONTEXT} does not reach a cluster. Skipping the Kubernetes cleanup."
    fi

    echo "Destroying the AWS resources with Terraform. Review the plan, then type yes to destroy them."
    terraform -chdir="$TERRAFORM_DIR" init -input=false
    terraform -chdir="$TERRAFORM_DIR" destroy
    remove_kubeconfig_entries

    echo
    echo "The AWS resources are destroyed. AWS reports costs with a delay of up to a day, so"
    echo "check the Billing and Cost Management console tomorrow for any remaining charges:"
    echo "  https://console.aws.amazon.com/costmanagement/home"
}

case "${1:-}" in
    prereqs)
        prereqs
        ;;
    up)
        up
        ;;
    down)
        down
        ;;
    *)
        echo "Usage: $0 prereqs|up|down" >&2
        exit 2
        ;;
esac
