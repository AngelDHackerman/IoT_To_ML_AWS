output "bucket_name" {
  description = "Nombre del bucket de bronze. Va en S3_BUCKET del .env del bridge."
  value       = aws_s3_bucket.bronze.id
}

output "bucket_arn" {
  value = aws_s3_bucket.bronze.arn
}

output "bridge_user_arn" {
  value = aws_iam_user.bridge.arn
}

output "bridge_policy_arn" {
  value = aws_iam_policy.bridge_write_bronze.arn
}

output "bridge_access_key_id" {
  description = "Access Key ID del bridge (si Terraform la gestiona)."
  value       = var.manage_bridge_access_key ? aws_iam_access_key.bridge[0].id : null
}

output "bridge_secret_access_key" {
  description = "Secret del bridge. Sensible: ya queda escrito en el perfil ~/.aws."
  value       = var.manage_bridge_access_key ? aws_iam_access_key.bridge[0].secret : null
  sensitive   = true
}
