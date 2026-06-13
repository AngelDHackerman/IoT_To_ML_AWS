# =====================================================================
# Usuario IAM runtime del bridge + política de mínimo privilegio
# =====================================================================

# Mínimo privilegio: el bridge SOLO escribe (PutObject) bajo su prefijo, y
# puede listar acotado a ese prefijo. Sin DeleteObject a propósito.
data "aws_iam_policy_document" "bridge_write_bronze" {
  statement {
    sid       = "WriteBronze"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.bronze.arn}/${var.data_prefix}/*"]
  }

  statement {
    sid       = "ListBucketScoped"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.bronze.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${var.data_prefix}/*"]
    }
  }
}

resource "aws_iam_policy" "bridge_write_bronze" {
  name        = var.bridge_policy_name
  description = "Minimo privilegio: el bridge solo escribe en ${var.data_prefix} del bucket de bronze"
  policy      = data.aws_iam_policy_document.bridge_write_bronze.json
}

resource "aws_iam_user" "bridge" {
  name = var.bridge_user_name
}

resource "aws_iam_user_policy_attachment" "bridge" {
  user       = aws_iam_user.bridge.name
  policy_arn = aws_iam_policy.bridge_write_bronze.arn
}

# Access key gestionada por Terraform. OJO: el secret queda en el state
# (texto plano) -> el state está gitignorado. Desactivable con la variable.
resource "aws_iam_access_key" "bridge" {
  count = var.manage_bridge_access_key ? 1 : 0
  user  = aws_iam_user.bridge.name
}

# Escribe el perfil ~/.aws del bridge para que `terraform apply` deje todo
# listo. terraform_data es nativo (no necesita el provider null).
resource "terraform_data" "bridge_profile" {
  count            = var.manage_bridge_access_key && var.write_local_profile ? 1 : 0
  triggers_replace = aws_iam_access_key.bridge[0].id

  provisioner "local-exec" {
    command = <<-EOT
      aws configure set aws_access_key_id "${aws_iam_access_key.bridge[0].id}" --profile "${var.bridge_profile_name}"
      aws configure set aws_secret_access_key "${aws_iam_access_key.bridge[0].secret}" --profile "${var.bridge_profile_name}"
      aws configure set region "${var.aws_region}" --profile "${var.bridge_profile_name}"
      aws configure set output json --profile "${var.bridge_profile_name}"
    EOT
  }
}
