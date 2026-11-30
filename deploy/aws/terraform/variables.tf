variable "region" {
  description = "AWS region of the cluster, the ECR repository, and the Bedrock endpoint that the agent calls."
  type        = string
  default     = "us-east-1"
}

variable "availability_zones" {
  description = "The two availability zones of the VPC, in the region. Change them together with the region, or when EKS reports that a zone does not support the cluster."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b"]

  validation {
    condition     = length(var.availability_zones) == 2
    error_message = "Set exactly two availability zones."
  }

  validation {
    condition     = alltrue([for zone in var.availability_zones : startswith(zone, var.region)])
    error_message = "Every availability zone must belong to the region in var.region."
  }
}

variable "name" {
  description = "Name of the EKS cluster and prefix of the other resource names."
  type        = string
  default     = "kube-triage"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.name))
    error_message = "The name must have 3 to 32 lowercase letters, digits, or hyphens, and start with a letter."
  }
}

variable "environment" {
  description = "Value of the Environment tag on every resource."
  type        = string
  default     = "demo"
}

variable "tags" {
  description = "Additional tags for every resource. The Project, Environment, ManagedBy, and Repository tags always apply."
  type        = map(string)
  default     = {}
}

variable "allowed_cidrs" {
  description = "CIDR blocks that may reach the public endpoint of the Kubernetes API, for example your own public IP address as a /32 block."
  type        = list(string)

  validation {
    condition     = length(var.allowed_cidrs) > 0
    error_message = "Set at least one CIDR block in allowed_cidrs."
  }

  validation {
    condition     = alltrue([for cidr in var.allowed_cidrs : can(cidrhost(cidr, 0))])
    error_message = "Every entry of allowed_cidrs must be a valid CIDR block, such as 203.0.113.10/32."
  }

  validation {
    condition     = !contains(var.allowed_cidrs, "0.0.0.0/0")
    error_message = "allowed_cidrs must not contain 0.0.0.0/0, which opens the API endpoint to the internet."
  }
}

variable "vpc_cidr" {
  description = "CIDR block of the VPC. The private and public subnets are carved out of it."
  type        = string
  default     = "10.40.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && tonumber(split("/", var.vpc_cidr)[1]) <= 16
    error_message = "vpc_cidr must be a valid CIDR block of size /16 or larger."
  }
}

variable "kubernetes_version" {
  description = "Kubernetes version of the cluster. Use a version in EKS standard support, as docs/aws-deployment.md describes."
  type        = string
  default     = "1.37"
}

variable "node_instance_types" {
  description = "Instance types of the Spot node group, all with 2 vCPUs, 4 GiB of memory, and the x86_64 architecture. Several types give Spot more capacity pools to choose from."
  type        = list(string)
  default     = ["t3.medium", "t3a.medium", "c5.large", "c5a.large", "c6i.large", "c6a.large"]

  validation {
    condition     = length(var.node_instance_types) >= 2
    error_message = "List at least two instance types, so that Spot can fall back to another capacity pool."
  }
}

variable "node_count" {
  description = "Number of nodes in the Spot node group."
  type        = number
  default     = 2

  validation {
    condition     = var.node_count >= 1 && var.node_count <= 5
    error_message = "node_count must be between 1 and 5."
  }
}

variable "bedrock_model_id" {
  description = "ID of the Bedrock foundation model that the agent may invoke through the inference profile. The default is Claude Haiku 4.5. docs/aws-deployment.md lists Claude Haiku 5.5, Claude Sonnet 5.5, and Claude Opus 5.5 as options."
  type        = string
  default     = "anthropic.claude-haiku-4-5-20251001-v1:0"
}

variable "bedrock_inference_profile_id" {
  description = "ID of the Bedrock inference profile that the agent calls. The profile must route to bedrock_model_id and exist in the region."
  type        = string
  default     = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

  validation {
    condition     = endswith(var.bedrock_inference_profile_id, ".${var.bedrock_model_id}")
    error_message = "bedrock_inference_profile_id must be the profile of bedrock_model_id, for example us.anthropic.claude-haiku-4-5-20251001-v1:0."
  }
}

variable "ecr_repository_name" {
  description = "Name of the ECR repository for the agent image."
  type        = string
  default     = "kube-triage-agent"
}

variable "budget_email" {
  description = "Email address that receives the budget alert. Empty creates no budget."
  type        = string
  default     = ""

  validation {
    condition     = var.budget_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be empty or a valid email address."
  }
}

variable "budget_limit_usd" {
  description = "Monthly spend of the whole AWS account, in USD, above which the budget alert sends an email."
  type        = number
  default     = 50

  validation {
    condition     = var.budget_limit_usd > 0
    error_message = "budget_limit_usd must be greater than zero."
  }
}
