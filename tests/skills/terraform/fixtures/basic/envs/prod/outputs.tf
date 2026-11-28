output "bucket" {
  value = aws_s3_bucket.logs[0].id
}

output "db_password" {
  value     = var.db_password
  sensitive = true
}
