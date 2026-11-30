resource "aws_ecr_repository" "agent" {
  name = var.ecr_repository_name

  # make aws-up pushes each build under a new tag, so tags never have to move.
  image_tag_mutability = "IMMUTABLE"

  # terraform destroy deletes the repository together with its images.
  force_delete = true

  image_scanning_configuration {
    scan_on_push = true
  }

  # The AWS managed key for ECR encrypts the images at no extra cost.
  encryption_configuration {
    encryption_type = "KMS"
  }
}

resource "aws_ecr_lifecycle_policy" "agent" {
  repository = aws_ecr_repository.agent.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Keep the last 10 images"
        selection = {
          tagStatus   = "any"
          countType   = "imageCountMoreThan"
          countNumber = 10
        }
        action = {
          type = "expire"
        }
      }
    ]
  })
}
