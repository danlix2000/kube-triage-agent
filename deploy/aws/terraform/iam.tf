locals {
  bedrock_inference_profile_arn = "arn:${local.partition}:bedrock:${var.region}:${local.account_id}:inference-profile/${var.bedrock_inference_profile_id}"

  # The inference profile routes each request to the model in one of several regions, so
  # the model ARN matches every region. The condition below allows these calls only when
  # they come through the inference profile.
  bedrock_model_arn = "arn:${local.partition}:bedrock:*::foundation-model/${var.bedrock_model_id}"
}

resource "aws_iam_role" "agent" {
  name        = "${var.name}-agent"
  description = "Role of the kube-triage-agent pod. It may only invoke the configured Bedrock model."

  # EKS Pod Identity assumes the role for the service account of the agent in this
  # cluster only. The session tags carry the cluster, namespace, and service account.
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "EksPodIdentity"
        Effect    = "Allow"
        Principal = { Service = "pods.eks.amazonaws.com" }
        Action    = ["sts:AssumeRole", "sts:TagSession"]
        Condition = {
          StringEquals = {
            "aws:RequestTag/eks-cluster-name"           = module.eks.cluster_name
            "aws:RequestTag/kubernetes-namespace"       = local.agent_namespace
            "aws:RequestTag/kubernetes-service-account" = local.agent_service_account
          }
        }
      }
    ]
  })
}

# The actions are written out in each statement, so that checkov can analyze the policy.
resource "aws_iam_policy" "agent_bedrock" {
  name        = "${var.name}-agent-bedrock"
  description = "Invoke the configured Bedrock model through its inference profile."

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeInferenceProfile"
        Effect   = "Allow"
        Action   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
        Resource = [local.bedrock_inference_profile_arn]
      },
      {
        Sid      = "InvokeModelThroughInferenceProfile"
        Effect   = "Allow"
        Action   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
        Resource = [local.bedrock_model_arn]
        Condition = {
          StringEquals = {
            "bedrock:InferenceProfileArn" = local.bedrock_inference_profile_arn
          }
        }
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agent_bedrock" {
  role       = aws_iam_role.agent.name
  policy_arn = aws_iam_policy.agent_bedrock.arn
}

resource "aws_eks_pod_identity_association" "agent" {
  cluster_name    = module.eks.cluster_name
  namespace       = local.agent_namespace
  service_account = local.agent_service_account
  role_arn        = aws_iam_role.agent.arn
}
