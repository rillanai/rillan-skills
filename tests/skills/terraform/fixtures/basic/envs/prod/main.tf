terraform {
  required_version = ">= 1.6.0"

  backend "s3" {
    bucket     = "acme-state"
    key        = "prod/terraform.tfstate"
    encrypt    = true
    access_key = "AKIAFAKE"
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = { source = "hashicorp/random", version = ">= 3.5" }
  }
}

provider "aws" {
  region = "us-east-1"
}

provider "aws" {
  alias  = "west"
  region = "us-west-2"
}

# resource "aws_instance" "commented" { ami = "x" }
/* resource "aws_instance" "block_commented" {
   } } */

module "network" {
  source = "../../modules/network"
  cidr   = var.cidr
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "5.1.0"
  name    = "prod"
}

resource "aws_s3_bucket" "logs" {
  count  = var.n
  bucket = "logs-${var.n}-{resource}"
  tags = {
    note = "a } { resource \"x\" \"y\" {"
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [tags]
  }
}

resource "aws_s3_bucket_policy" "logs" {
  provider   = aws.west
  bucket     = aws_s3_bucket.logs[0].id
  policy     = <<-EOF
    {
      "resource": "${aws_s3_bucket.logs[0].arn}",
      "note": "} resource \"fake\" \"z\" {"
    }
    EOF
  depends_on = [data.terraform_remote_state.core]
}

data "terraform_remote_state" "core" {
  backend = "s3"
  config = {
    bucket = "acme-state"
    key    = "core/terraform.tfstate"
  }
}

moved {
  from = aws_s3_bucket.old_logs
  to   = aws_s3_bucket.logs
}
