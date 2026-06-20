# Infra — Terraform (capa bronze)

Infraestructura como código para la capa bronze del pipeline `IoT_to_ML`.
Reconstruye con un `terraform apply`: bucket S3, cifrado, lifecycle, política
TLS-only, y el usuario IAM de mínimo privilegio del bridge con su access key.

> Alcance actual: solo bronze (#0.1 del roadmap, traído al #6.1).
> IoT Core / Firehose / Glue / SNS se añadirán en módulos siguientes.

## Qué gestiona / qué no

| Gestionado por Terraform | NO gestionado (a propósito) |
|---|---|
| Bucket `iot-to-ml-bronze-*` (versioning, SSE-S3, public access block, lifecycle, bucket policy TLS-only) | Usuario admin `angel-adming` — es la identidad *bootstrap* que Terraform usa como provider |
| Política IAM + usuario `iot-to-ml-bridge` + attachment | El archivo `~/.aws/credentials` en sí (Terraform no maneja archivos; se escribe vía `local-exec`) |
| Access key del bridge + escritura del perfil `iot-to-ml-bridge` | |

## Requisitos

- Terraform >= 1.5 (los bloques `import {}` lo exigen).
- AWS CLI configurado con el perfil admin `default` (= `angel-adming`).
  Verifica: `aws sts get-caller-identity` debe devolver el usuario admin.

## Uso

> **Estado (2026-06-19):** la adopción (Escenario A) ya se ejecutó en la cuenta
> `913524903233`: los recursos están en el state de Terraform, la access key fue
> rotada a una gestionada por TF, y `imports.tf` se eliminó. En esta cuenta el
> día a día es `terraform plan` / `apply` normal. El Escenario A queda como
> referencia histórica; el B es el camino para una cuenta nueva.

### Escenario A — Adoptar lo que ya existe (esta cuenta, una sola vez)

Los recursos ya se crearon a mano por CLI. `imports.tf` hace que Terraform los
adopte en su state en vez de recrearlos (los datos del bucket quedan intactos).

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars   # ajusta si hace falta
terraform init
terraform plan      # debe mostrar: imports + crear (lifecycle, bucket policy, access key)
terraform apply
```

Tras un apply exitoso:

1. **Borra el access key viejo** (el creado a mano por CLI). Lista las keys y
   borra la que NO coincide con el output `bridge_access_key_id`:
   ```bash
   aws iam list-access-keys --user-name iot-to-ml-bridge
   aws iam delete-access-key --user-name iot-to-ml-bridge --access-key-id <LA_VIEJA>
   ```
   El perfil `~/.aws` ya apunta a la nueva (la escribió `local-exec`), así que
   el bridge sigue funcionando sin tocar nada.

2. **Borra `imports.tf`** — su trabajo (adopción) ya está hecho:
   ```bash
   git rm imports.tf   # o rm imports.tf
   ```

### Escenario B — Cuenta nueva / desde cero (el "empaquetado")

Sin `imports.tf`, y con un `bucket_name`/`account_id` propios en
`terraform.tfvars`:

```bash
cd infra/terraform
terraform init
terraform apply     # crea TODO desde cero, incluida la access key y el perfil
```

El output `bucket_name` va en `S3_BUCKET` del `.env` del bridge; el bridge usa
el perfil vía `AWS_PROFILE=iot-to-ml-bridge`.

## ⚠️ Seguridad del state

`terraform.tfstate` contiene el **secret** de la access key en texto plano.
El `.gitignore` ya lo excluye. **Nunca** lo commitees. Para trabajo en equipo,
migrar a un backend remoto cifrado (S3 + DynamoDB lock) — pendiente del roadmap.

Si prefieres no tener el secret en el state: pon `manage_bridge_access_key =
false` y gestiona la key/el perfil a mano con `aws configure`.
