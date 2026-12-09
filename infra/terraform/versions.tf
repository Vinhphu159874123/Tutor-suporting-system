terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Optional: enable S3 remote state when collaborating across multiple machines.
  # backend "s3" {
  #   bucket       = "your-tss-terraform-state-bucket"
  #   key          = "tss-rke2/terraform.tfstate"
  #   region       = "ap-southeast-1"
  #   encrypt      = true
  #   use_lockfile = true
  # }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "tutor-supporting-system"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
