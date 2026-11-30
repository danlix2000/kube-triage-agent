module "vpc" {
  #checkov:skip=CKV_TF_1:The registry module is pinned to an exact version, which Dependabot updates.
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.9.0"

  name = var.name
  cidr = var.vpc_cidr
  azs  = local.azs

  # The nodes run in the private subnets, a /20 per zone so that the VPC CNI has room for
  # pod addresses. The public subnets hold only the NAT gateway.
  private_subnets = [for index, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, index)]
  public_subnets  = [for index, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + index)]

  # One NAT gateway in the first zone serves both private subnets. This costs a third of
  # one gateway per zone, but the nodes lose outbound access while that zone is down.
  enable_nat_gateway = true
  single_nat_gateway = true

  tags = local.tags
}
