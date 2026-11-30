output "region" {
  description = "AWS region of the deployment."
  value       = var.region
}

output "cluster_name" {
  description = "Name of the EKS cluster."
  value       = module.eks.cluster_name
}

output "kubernetes_version" {
  description = "Kubernetes version of the EKS cluster."
  value       = module.eks.cluster_version
}

output "ecr_repository_url" {
  description = "URL of the ECR repository for the agent image."
  value       = aws_ecr_repository.agent.repository_url
}

output "agent_role_arn" {
  description = "ARN of the IAM role that EKS Pod Identity gives the agent."
  value       = aws_iam_role.agent.arn
}

output "bedrock_model" {
  description = "Inference profile ID that the agent passes to Bedrock as its model."
  value       = var.bedrock_inference_profile_id
}

output "update_kubeconfig_command" {
  description = "Command that adds the cluster to your kubeconfig, as make aws-up runs it."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name} --alias kube-triage-aws"
}
