// resource "aws_vpc" "fake" {
locals {
  az_count = 2
  name     = "net"
}

resource "aws_vpc" "this" {
  cidr_block = var.cidr
}

resource "aws_subnet" "this" {
  for_each  = var.subnets
  vpc_id    = aws_vpc.this.id
  user_data = <<EOT
#!/bin/sh
echo "resource { ${local.name} }"
EOT

  lifecycle {
    create_before_destroy = true
    prevent_destroy       = false
  }
}

variable "cidr" {
  type = string
}

variable "subnets" {
  type    = map(string)
  default = {}
}

output "vpc_id" {
  value = aws_vpc.this.id
}
