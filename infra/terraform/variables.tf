variable "aws_region" {
  description = "Región AWS para todo el stack."
  type        = string
  default     = "us-east-1"
}

variable "admin_profile" {
  description = "Perfil de ~/.aws con permisos admin que Terraform usa como provider."
  type        = string
  default     = "default"
}

variable "account_id" {
  description = "ID de cuenta AWS. Solo se usa para construir ARNs en los import {} de adopción."
  type        = string
  default     = "913524903233"
}

variable "bucket_name" {
  description = "Nombre global-único del bucket de bronze."
  type        = string
  default     = "iot-to-ml-bronze-913524903233"
}

variable "data_prefix" {
  description = "Prefijo dentro del bucket donde el bridge escribe. Acota la política mínima."
  type        = string
  default     = "bronze/dht22"
}

variable "bridge_user_name" {
  description = "Usuario IAM runtime que usa el bridge (mínimo privilegio)."
  type        = string
  default     = "iot-to-ml-bridge"
}

variable "bridge_policy_name" {
  description = "Nombre de la política de mínimo privilegio del bridge."
  type        = string
  default     = "iot-to-ml-bridge-write-bronze"
}

variable "manage_bridge_access_key" {
  description = "Si Terraform crea y gestiona la access key del bridge (el secret queda en el state)."
  type        = bool
  default     = true
}

variable "write_local_profile" {
  description = "Si tras crear la key se escribe el perfil en ~/.aws vía `aws configure set`."
  type        = bool
  default     = true
}

variable "bridge_profile_name" {
  description = "Nombre del perfil ~/.aws que usa el bridge (coincide con AWS_PROFILE del .env)."
  type        = string
  default     = "iot-to-ml-bridge"
}

variable "noncurrent_version_expiration_days" {
  description = "Días tras los que se borran versiones NO actuales (versioning está ON en bronze)."
  type        = number
  default     = 30
}

variable "abort_incomplete_mpu_days" {
  description = "Días tras los que se abortan multipart uploads incompletos (ahorro de costo)."
  type        = number
  default     = 7
}
