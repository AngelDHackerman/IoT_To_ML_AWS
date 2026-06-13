"""Bridge ESP32 → S3 bronze (Fase 1 del pipeline IoT_to_ML).

Lee líneas JSON por el puerto serie del ESP32, valida cada lectura,
las acumula en un buffer local JSONL, y cada `BATCH_SECONDS` rota el
buffer y lo sube a S3 bajo `bronze/dht22/dt=.../hh=.../`.

Si la subida falla, el archivo queda en `data/pending/` y se reintenta
en el siguiente ciclo. Si el bridge se cae, los archivos `pending/`
se procesan al reiniciar.

Uso:
    python bridge.py            # lee config desde .env
    python bridge.py --dry-run  # corre sin subir a S3 (solo buffer local)
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import serial
from dotenv import load_dotenv

from s3_uploader import S3Uploader
from validator import validate_line

log = logging.getLogger("bridge")

DATA_DIR = Path(__file__).parent / "data"
PENDING_DIR = DATA_DIR / "pending"
CURRENT_BUFFER = DATA_DIR / "buffer-current.jsonl"


class Stats:
    def __init__(self):
        self.received = 0
        self.valid = 0
        self.invalid = 0
        self.uploaded_files = 0
        self.failed_uploads = 0
        self.last_temp: float | None = None
        self.last_humidity: float | None = None

    def line(self) -> str:
        # Si no hay temperatura aún, muestra "—"; si la hay, formatea a 2 decimales
        temp = f"{self.last_temp:.2f}°C" if self.last_temp is not None else "—"
        hum = f"{self.last_humidity:.2f}%" if self.last_humidity is not None else "—"
        return (
            f"[stats] recibidas={self.received} válidas={self.valid} "
            f"inválidas={self.invalid} subidas={self.uploaded_files} "
            f"fallos_upload={self.failed_uploads} última={temp} {hum}"
        )


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


def rotate_buffer(now: datetime) -> Path | None:
    """Renombra el buffer actual a un archivo pending/ y devuelve su ruta.

    Devuelve None si el buffer estaba vacío o no existía.
    """
    if not CURRENT_BUFFER.exists() or CURRENT_BUFFER.stat().st_size == 0:
        return None
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    rotated = PENDING_DIR / f"batch-{stamp}.jsonl"
    CURRENT_BUFFER.rename(rotated)
    return rotated


def flush_pending(uploader: S3Uploader | None, stats: Stats) -> None:
    """Intenta subir todos los archivos en pending/. Borra los exitosos."""
    if not PENDING_DIR.exists():
        return
    for path in sorted(PENDING_DIR.glob("batch-*.jsonl")):
        # El nombre `batch-YYYYMMDDTHHMMSSZ.jsonl` codifica el inicio del batch.
        try:
            stamp = path.stem.split("batch-", 1)[1]
            batch_start = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            )
        except (IndexError, ValueError):
            batch_start = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)

        # test para --dry-run, no uploader creado
        if uploader is None:
            log.info("[dry-run] no subo %s (quedará en pending/)", path.name)
            continue

        try:
            s3_uri = uploader.upload(path, batch_start)
            log.info("Subido %s → %s", path.name, s3_uri)
            path.unlink()
            stats.uploaded_files += 1
        except Exception:
            stats.failed_uploads += 1
            log.warning("Falló subida de %s; queda en pending/ para reintentar", path.name)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="ESP32 → S3 bronze bridge")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="No sube a S3; solo escribe el buffer local y rota a pending/",
    )
    return p.parse_args()


def main() -> int:
    setup_logging()
    args = parse_args()
    load_dotenv(Path(__file__).parent / ".env")

    serial_port = os.environ.get("SERIAL_PORT", "/dev/ttyS7")
    baud_rate = int(os.environ.get("BAUD_RATE", "115200"))
    serial_settle_s = float(os.environ.get("SERIAL_SETTLE_SECONDS", "2.0"))
    device_id = os.environ.get("DEVICE_ID", "esp32-dht22-01")
    batch_seconds = int(os.environ.get("BATCH_SECONDS", "60"))
    batch_max_records = int(os.environ.get("BATCH_MAX_RECORDS", "500"))

    uploader: S3Uploader | None = None
    if not args.dry_run:
        bucket = os.environ.get("S3_BUCKET", "").strip()
        if not bucket or bucket.endswith("CAMBIAME"):
            log.error("S3_BUCKET no está configurado en .env. Aborta (usa --dry-run para probar sin AWS).")
            return 2
        uploader = S3Uploader(
            bucket=bucket,
            prefix=os.environ.get("S3_PREFIX", "bronze/dht22"),
            region=os.environ.get("AWS_REGION", "us-east-1"),
            device_id=device_id,
        )
        log.info("S3 destino: s3://%s/%s/", bucket, uploader.prefix)
    else:
        log.info("Corriendo en --dry-run: no se subirá nada a S3")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PENDING_DIR.mkdir(parents=True, exist_ok=True)

    stats = Stats()
    # Subir lo que haya quedado de una corrida anterior antes de empezar a leer.
    flush_pending(uploader, stats)

    stop = False

    def _shutdown(_signum, _frame):
        nonlocal stop
        log.info("Señal recibida; cerrando ordenadamente…")
        stop = True

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    log.info("Abriendo serial %s @ %d baud…", serial_port, baud_rate)
    try:
        ser = serial.Serial(serial_port, baud_rate, timeout=1)
    except serial.SerialException as exc:
        log.error("No pude abrir %s: %s", serial_port, exc)
        return 3

    # Abrir el puerto suele resetear el ESP32 (toggle de DTR/RTS), que arranca
    # escupiendo basura de boot del bootloader. Esperamos a que estabilice y
    # descartamos el buffer de entrada para no contaminar métricas ni bronze.
    if serial_settle_s > 0:
        log.info(
            "Esperando %.1fs a que el ESP32 estabilice; descarto basura de boot…",
            serial_settle_s,
        )
        time.sleep(serial_settle_s)
        ser.reset_input_buffer()

    batch_start = datetime.now(timezone.utc)
    batch_records = 0
    last_stats_print = time.monotonic()

    try:
        with ser:
            while not stop:
                raw = ser.readline().decode("utf-8", errors="replace")
                if raw:
                    stats.received += 1
                    result = validate_line(raw)
                    if result.ok and result.record is not None:
                        record = result.record
                        record["device_id"] = device_id
                        # ingest_ts en el host para luego medir lag end-to-end en silver.
                        record["ingest_ts_ms"] = int(time.time() * 1000)
                        with CURRENT_BUFFER.open("a", encoding="utf-8") as f:
                            import json  # tardío para no pagar el import si no hay datos

                            f.write(json.dumps(record) + "\n")
                        stats.valid += 1
                        stats.last_temp = float(record["temperature_c"])
                        stats.last_humidity = float(record["humidity_pct"])
                        batch_records += 1
                    else:
                        stats.invalid += 1
                        log.debug("Línea inválida: %s", result.reason)

                now = datetime.now(timezone.utc)
                elapsed = (now - batch_start).total_seconds()
                should_rotate = elapsed >= batch_seconds or batch_records >= batch_max_records
                if should_rotate and batch_records > 0:
                    rotated = rotate_buffer(batch_start)
                    if rotated is not None:
                        log.info(
                            "Rotado batch (%d registros en %.1fs) → %s",
                            batch_records,
                            elapsed,
                            rotated.name,
                        )
                        flush_pending(uploader, stats)
                    batch_start = now
                    batch_records = 0

                if time.monotonic() - last_stats_print > 10:
                    log.info(stats.line())
                    last_stats_print = time.monotonic()
    finally:
        # Al cerrar, rotar lo que tengamos y dejarlo en pending para próxima corrida.
        rotated = rotate_buffer(batch_start)
        if rotated is not None:
            log.info("Cierre: dejé el buffer pendiente en %s", rotated.name)
            flush_pending(uploader, stats)
        log.info("Final %s", stats.line())

    return 0


if __name__ == "__main__":
    sys.exit(main())
