variable "cidr" {
  type = string
  validation {
    condition     = can(cidrhost(var.cidr, 0))
    error_message = "Must be a CIDR { block }."
  }
}

variable "db_password" {
  type      = string
  sensitive = true
}

variable "n" {
  type    = number
  default = 1
}
