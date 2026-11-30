provider "aws" {
  region = var.region

  # Every resource that the provider creates carries these tags. The modules also receive
  # them, so that the instances and volumes that the node group launches carry them too.
  default_tags {
    tags = local.tags
  }
}
