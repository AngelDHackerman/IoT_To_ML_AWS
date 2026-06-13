# Terraform se autentica como el usuario ADMIN (perfil `default` = angel-adming).
# Ese usuario NO se gestiona aquí a propósito: es la identidad bootstrap que
# Terraform necesita para crear todo lo demás.
provider "aws" {
  region  = var.aws_region
  profile = var.admin_profile

  default_tags {
    tags = {
      Project   = "IoT_to_ML"
      ManagedBy = "Terraform"
      Layer     = "bronze"
    }
  }
}
