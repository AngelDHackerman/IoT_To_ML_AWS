"""Sube archivos JSONL a S3 bajo un esquema de particionado Hive-style.

Ruta final:  s3://{bucket}/{prefix}/dt=YYYY-MM-DD/hh=HH/{device}-{epoch_ms}.jsonl

Este layout es directamente queryable por Athena/Glue sin transformación,
y es el contrato esperado por la capa silver más adelante.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger(__name__)


class S3Uploader:
    def __init__(self, bucket: str, prefix: str, region: str, device_id: str):
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.device_id = device_id
        self.client = boto3.client("s3", region_name=region)

    def _key_for(self, batch_start: datetime) -> str:
        # Particionado por día y hora UTC — alinea con cómo Athena espera particiones.
        ts_utc = batch_start.astimezone(timezone.utc)
        epoch_ms = int(ts_utc.timestamp() * 1000)
        return (
            f"{self.prefix}/"
            f"dt={ts_utc:%Y-%m-%d}/"
            f"hh={ts_utc:%H}/"
            f"{self.device_id}-{epoch_ms}.jsonl"
        )

    def upload(self, local_path: Path, batch_start: datetime) -> str:
        """Sube un archivo JSONL local. Devuelve la clave S3 resultante.

        Lanza la excepción de boto3 al caller para que pueda reintentar.
        """
        key = self._key_for(batch_start)
        try:
            self.client.upload_file(
                Filename=str(local_path),
                Bucket=self.bucket,
                Key=key,
                ExtraArgs={"ContentType": "application/x-ndjson"},
            )
        except (BotoCoreError, ClientError):
            log.exception("Falló upload a s3://%s/%s", self.bucket, key)
            raise
        return f"s3://{self.bucket}/{key}"
