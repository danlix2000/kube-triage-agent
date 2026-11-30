# Look up the configured zones to fail early when one of them is not available.
data "aws_availability_zones" "selected" {
  state = "available"

  filter {
    name   = "zone-name"
    values = var.availability_zones
  }

  lifecycle {
    postcondition {
      condition     = length(self.names) == length(var.availability_zones)
      error_message = "An availability zone in var.availability_zones does not exist or is not available in the region."
    }
  }
}

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  # Two availability zones are the minimum for an EKS cluster.
  azs = data.aws_availability_zones.selected.names

  # The namespace and the service account of the agent, as make aws-up installs the chart.
  # They must match the release in scripts/lib.sh for EKS Pod Identity to apply.
  agent_namespace       = "kube-triage"
  agent_service_account = "kube-triage-agent"

  tags = merge(var.tags, {
    Project     = "kube-triage-agent"
    Environment = var.environment
    ManagedBy   = "terraform"
    Repository  = "github.com/danlix2000/kube-triage-agent"
  })
}
