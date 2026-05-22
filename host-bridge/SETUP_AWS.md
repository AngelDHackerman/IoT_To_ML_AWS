# Setup de AWS para la capa bronze

Esta guía deja todo lo necesario para que el bridge pueda subir lecturas a S3.
Solo hay que hacerla **una vez**.

## 1. Crear bucket S3

En la consola de AWS o vía CLI (más adelante):

- **Nombre sugerido:** `iot-to-ml-bronze-<algo-único>` (los nombres de bucket son globales).
- **Región:** quédate con una sola para todo el proyecto (p.ej. `us-east-1`).
- **Block Public Access:** déjalo activado (default). Esto es interno.
- **Versioning:** opcional. Recomendado activarlo en bronze para no perder datos si algo se sobrescribe por error.

## 2. Crear un IAM user solo para el bridge

Principio de mínimo privilegio: el bridge no debe usar tus credenciales personales ni root.

1. **IAM → Users → Create user**
2. Nombre: `iot-to-ml-bridge`
3. **Sin** acceso a consola; solo *Programmatic access* (Access key).
4. **Permisos:** *Attach policies directly* → *Create policy* → JSON, pega esto reemplazando `<BUCKET>`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "WriteBronze",
      "Effect": "Allow",
      "Action": ["s3:PutObject"],
      "Resource": "arn:aws:s3:::<BUCKET>/bronze/dht22/*"
    },
    {
      "Sid": "ListBucketScoped",
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::<BUCKET>",
      "Condition": {
        "StringLike": { "s3:prefix": ["bronze/dht22/*"] }
      }
    }
  ]
}
```

Nombra la política `iot-to-ml-bridge-write-bronze` y adjúntala al user.

5. Genera **Access Key** para el user → guarda `AWS_ACCESS_KEY_ID` y `AWS_SECRET_ACCESS_KEY`.

## 3. Configurar el CLI en WSL

Instala AWS CLI v2 si no lo tienes:

```bash
sudo apt-get update && sudo apt-get install -y unzip curl
curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o awscli.zip
unzip awscli.zip && sudo ./aws/install
aws --version
```

Configura las credenciales del user nuevo (no las tuyas personales):

```bash
aws configure
# AWS Access Key ID:     <pega>
# AWS Secret Access Key: <pega>
# Default region name:   us-east-1
# Default output format: json
```

Verifica que puedes escribir al bucket:

```bash
echo '{"hola":"mundo"}' > /tmp/ping.jsonl
aws s3 cp /tmp/ping.jsonl s3://<BUCKET>/bronze/dht22/_smoke-test.jsonl
aws s3 ls s3://<BUCKET>/bronze/dht22/
aws s3 rm s3://<BUCKET>/bronze/dht22/_smoke-test.jsonl
```

Si los tres comandos pasan, AWS está listo.

## 4. Rellenar `.env` del bridge

```bash
cd host-bridge
cp .env.example .env
# edita .env y pon tu S3_BUCKET y AWS_REGION reales
```

El bridge **no** necesita ver las access keys directamente: `boto3` las lee de
`~/.aws/credentials` automáticamente, que es como debe ser.
