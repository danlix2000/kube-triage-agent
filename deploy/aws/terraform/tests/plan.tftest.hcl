# Plan-only tests of the resources of this configuration. The AWS provider is mocked and
# the VPC and EKS modules are replaced by fixed outputs, so the tests need no AWS
# credentials and never contact AWS.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-1a", "us-east-1b"]
    }
  }
}

override_module {
  target = module.vpc
  outputs = {
    vpc_id          = "vpc-0123456789abcdef0"
    private_subnets = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  }
}

override_module {
  target = module.eks
  outputs = {
    cluster_name    = "kube-triage"
    cluster_arn     = "arn:aws:eks:us-east-1:123456789012:cluster/kube-triage"
    cluster_version = "1.37"
  }
}

variables {
  allowed_cidrs = ["203.0.113.10/32"]
}

run "agent_may_only_invoke_the_default_model" {
  command = plan

  assert {
    condition = alltrue([
      for statement in jsondecode(aws_iam_policy.agent_bedrock.policy).Statement :
      statement.Effect == "Allow" && toset(statement.Action) == toset(["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"])
    ])
    error_message = "Every statement must allow exactly bedrock:InvokeModel and bedrock:InvokeModelWithResponseStream."
  }

  assert {
    condition     = jsondecode(aws_iam_policy.agent_bedrock.policy).Statement[0].Resource == ["arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0"]
    error_message = "The first statement must name only the inference profile of Claude Haiku 4.5."
  }

  assert {
    condition     = jsondecode(aws_iam_policy.agent_bedrock.policy).Statement[1].Resource == ["arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0"]
    error_message = "The second statement must name only the Claude Haiku 4.5 foundation model."
  }

  assert {
    condition     = jsondecode(aws_iam_policy.agent_bedrock.policy).Statement[1].Condition.StringEquals["bedrock:InferenceProfileArn"] == "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0"
    error_message = "The model must be reachable only through the inference profile."
  }

  assert {
    condition     = output.bedrock_model == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    error_message = "make aws-up must pass the inference profile of Claude Haiku 4.5 to the agent."
  }
}

run "haiku_5_5_can_replace_the_default_model" {
  command = plan

  variables {
    bedrock_model_id             = "anthropic.claude-haiku-5-5"
    bedrock_inference_profile_id = "us.anthropic.claude-haiku-5-5"
  }

  assert {
    condition = [for statement in jsondecode(aws_iam_policy.agent_bedrock.policy).Statement : statement.Resource] == [
      ["arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-haiku-5-5"],
      ["arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-5-5"],
    ]
    error_message = "The policy must name only Claude Haiku 5.5 and its inference profile."
  }

  assert {
    condition     = output.bedrock_model == "us.anthropic.claude-haiku-5-5"
    error_message = "make aws-up must pass the Haiku 5.5 inference profile to the agent."
  }
}

run "sonnet_can_replace_the_default_model" {
  command = plan

  variables {
    bedrock_model_id             = "anthropic.claude-sonnet-5-5"
    bedrock_inference_profile_id = "us.anthropic.claude-sonnet-5-5"
  }

  assert {
    condition = [for statement in jsondecode(aws_iam_policy.agent_bedrock.policy).Statement : statement.Resource] == [
      ["arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-5-5"],
      ["arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-5-5"],
    ]
    error_message = "The policy must name only Claude Sonnet 5.5 and its inference profile."
  }

  assert {
    condition     = output.bedrock_model == "us.anthropic.claude-sonnet-5-5"
    error_message = "make aws-up must pass the Sonnet inference profile to the agent."
  }
}

run "opus_can_replace_the_default_model" {
  command = plan

  variables {
    bedrock_model_id             = "anthropic.claude-opus-5-5"
    bedrock_inference_profile_id = "us.anthropic.claude-opus-5-5"
  }

  assert {
    condition = [for statement in jsondecode(aws_iam_policy.agent_bedrock.policy).Statement : statement.Resource] == [
      ["arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-opus-5-5"],
      ["arn:aws:bedrock:*::foundation-model/anthropic.claude-opus-5-5"],
    ]
    error_message = "The policy must name only Claude Opus 5.5 and its inference profile."
  }

  assert {
    condition     = output.bedrock_model == "us.anthropic.claude-opus-5-5"
    error_message = "make aws-up must pass the Opus inference profile to the agent."
  }
}

run "only_the_agent_service_account_assumes_the_role" {
  command = plan

  assert {
    condition     = jsondecode(aws_iam_role.agent.assume_role_policy).Statement[0].Principal.Service == "pods.eks.amazonaws.com"
    error_message = "Only EKS Pod Identity may assume the role."
  }

  assert {
    condition = jsondecode(aws_iam_role.agent.assume_role_policy).Statement[0].Condition.StringEquals == {
      "aws:RequestTag/eks-cluster-name"           = "kube-triage"
      "aws:RequestTag/kubernetes-namespace"       = "kube-triage"
      "aws:RequestTag/kubernetes-service-account" = "kube-triage-agent"
    }
    error_message = "The trust policy must name the cluster, namespace, and service account of the agent."
  }

  assert {
    condition     = aws_eks_pod_identity_association.agent.namespace == "kube-triage" && aws_eks_pod_identity_association.agent.service_account == "kube-triage-agent"
    error_message = "The Pod Identity association must match the release that make aws-up installs."
  }
}

run "ecr_scans_images_and_keeps_ten" {
  command = plan

  assert {
    condition     = aws_ecr_repository.agent.image_scanning_configuration[0].scan_on_push
    error_message = "The repository must scan every pushed image."
  }

  assert {
    condition     = jsondecode(aws_ecr_lifecycle_policy.agent.policy).rules[0].selection.countNumber == 10
    error_message = "The lifecycle policy must keep the last 10 images."
  }
}

run "budget_is_optional" {
  command = plan

  assert {
    condition     = length(aws_budgets_budget.monthly) == 0
    error_message = "No budget is created without budget_email."
  }
}

run "budget_emails_the_configured_address" {
  command = plan

  variables {
    budget_email     = "alerts@example.com"
    budget_limit_usd = 25
  }

  assert {
    condition     = aws_budgets_budget.monthly[0].limit_amount == "25"
    error_message = "The budget limit must come from budget_limit_usd."
  }

  assert {
    condition     = one(aws_budgets_budget.monthly[0].notification).subscriber_email_addresses == toset(["alerts@example.com"])
    error_message = "The budget must email budget_email."
  }
}

run "api_endpoint_rejects_the_whole_internet" {
  command = plan

  variables {
    allowed_cidrs = ["0.0.0.0/0"]
  }

  expect_failures = [var.allowed_cidrs]
}

run "availability_zones_must_belong_to_the_region" {
  command = plan

  variables {
    availability_zones = ["us-west-2a", "us-west-2b"]
  }

  expect_failures = [var.availability_zones]
}

run "inference_profile_must_match_the_model" {
  command = plan

  variables {
    bedrock_model_id             = "anthropic.claude-haiku-4-5-20251001-v1:0"
    bedrock_inference_profile_id = "us.anthropic.claude-opus-5-5"
  }

  expect_failures = [var.bedrock_inference_profile_id]
}
