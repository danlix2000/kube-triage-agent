module "eks" {
  #checkov:skip=CKV_TF_1:The registry module is pinned to an exact version, which Dependabot updates.
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = var.name
  kubernetes_version = var.kubernetes_version

  # Stay in standard support. At its end, EKS upgrades the cluster to the next version
  # instead of moving it to extended support, which costs six times as much per hour.
  upgrade_policy = {
    support_type = "STANDARD"
  }

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  # The public endpoint answers only the allowed CIDR blocks. The nodes use the private one.
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.allowed_cidrs
  endpoint_private_access      = true

  # Access entries only, with the identity that runs Terraform as cluster administrator.
  authentication_mode                      = "API"
  enable_cluster_creator_admin_permissions = true

  # The agent receives AWS credentials from EKS Pod Identity, so no OIDC provider is needed.
  enable_irsa = false

  # The audit log records every request of the agent, which shows that it only reads. A
  # short retention keeps the CloudWatch Logs cost low.
  enabled_log_types                      = ["audit", "authenticator"]
  cloudwatch_log_group_retention_in_days = 7

  # Kubernetes Secrets are encrypted with a KMS key that the module creates. After the
  # cluster is destroyed, the key is deleted after the shortest waiting period.
  kms_key_deletion_window_in_days = 7
  deletion_protection             = false

  addons = {
    coredns = {}
    eks-pod-identity-agent = {
      before_compute = true
    }
    kube-proxy = {}
    vpc-cni = {
      before_compute = true
    }
  }

  eks_managed_node_groups = {
    spot = {
      ami_type       = "AL2023_x86_64_STANDARD"
      capacity_type  = "SPOT"
      instance_types = var.node_instance_types

      min_size     = var.node_count
      desired_size = var.node_count
      # One spare instance lets Spot capacity rebalancing start a replacement node
      # before an interrupted node stops.
      max_size = var.node_count + 1

      block_device_mappings = {
        root = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 20
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
          }
        }
      }
    }
  }

  tags = local.tags
}
