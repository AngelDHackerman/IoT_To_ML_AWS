# =====================================================================
# ADOPCIÓN DE RECURSOS EXISTENTES — paso ÚNICO
# =====================================================================
# Estos recursos se crearon a mano por CLI antes de existir este Terraform.
# Los bloques `import {}` hacen que el primer `terraform apply` los ADOPTE
# en el state en vez de intentar recrearlos (sin tocar los datos del bucket).
#
# >>> Tras el primer apply exitoso, BORRA este archivo. <<<
# A partir de ahí, en una cuenta nueva, el código crea todo desde cero.
#
# Nota: la access key NO se importa (AWS no devuelve el secret). Terraform
# crea una nueva; la vieja se borra a mano después (ver README).
# =====================================================================

import {
  to = aws_s3_bucket.bronze
  id = var.bucket_name
}

import {
  to = aws_s3_bucket_versioning.bronze
  id = var.bucket_name
}

import {
  to = aws_s3_bucket_public_access_block.bronze
  id = var.bucket_name
}

import {
  to = aws_s3_bucket_server_side_encryption_configuration.bronze
  id = var.bucket_name
}

import {
  to = aws_iam_policy.bridge_write_bronze
  id = "arn:aws:iam::${var.account_id}:policy/${var.bridge_policy_name}"
}

import {
  to = aws_iam_user.bridge
  id = var.bridge_user_name
}

import {
  to = aws_iam_user_policy_attachment.bridge
  id = "${var.bridge_user_name}/arn:aws:iam::${var.account_id}:policy/${var.bridge_policy_name}"
}
