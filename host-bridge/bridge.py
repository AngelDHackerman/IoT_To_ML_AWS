"""Bridge ESP32 → S3 bronze (Fase 1 del pipeline IoT_to_ML).

Lee líneas JSON por el puerto serie del ESP32, valida cada lectura, y la
*encola* en un buffer SQLite store-and-forward (`data/buffer.db`). Un hilo
publicador aparte reclama lotes de la cola y los sube a S3 bajo
`bronze/dht22/dt=.../hh=.../`.

Tolerancia a fallos (el corazón de Fase 1):
- Cada lectura validada se persiste en SQLite ANTES de intentar subirla.
- Si la subida falla por outage (sin red / credenciales), el lote vuelve a la
  cola sin penalización y se reintenta → cero pérdida.
- Si el proceso muere a mitad de una subida (kill -9), las filas `inflight`
  se reincorporan a `pending` al reiniciar (`requeue_inflight`).

Uso:
    python bridge.py            # lee config desde .env
    python bridge.py --dry-run  # encola en SQLite pero NO sube a S3
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime
from functools import partial
from pathlib import Path

import serial
from dotenv import load_dotenv

from s3_uploader import S3Uploader
from sqlite_store import Reading, SqliteStore
from uploader_worker import DrainOutcome, drain_once
from validator import validate_line

log = logging.getLogger("bridge")

DATA_DIR = Path(__file__).parent / "data"
DB_PATH = DATA_DIR / "buffer.db"


class Stats:
    def __init__(self):
        self.received = 0
        self.valid = 0
        self.invalid = 0
        self.uploaded_batches = 0
        self.uploaded_records = 0
        self.failed_uploads = 0
        self.last_temp: float | None = None
        self.last_humidity: float | None = None

    def line(self, counts: dict[str, int] | None = None) -> str:
        # Si no hay temperatura aún, muestra "—"; si la hay, formatea a 2 decimales
        temp = f"{self.last_temp:.2f}°C" if self.last_temp is not None else "—"
        hum = f"{self.last_humidity:.2f}%" if self.last_humidity is not None else "—"
        queue = ""
        if counts is not None:
            queue = (
                f" cola[pending={counts.get('pending', 0)} "
                f"inflight={counts.get('inflight', 0)} "
                f"dead={counts.get('dead', 0)}]"
            )
        return (
            f"[stats] recibidas={self.received} válidas={self.valid} "
            f"inválidas={self.invalid} lotes_subidos={self.uploaded_batches} "
            f"lecturas_subidas={self.uploaded_records} fallos={self.failed_uploads}"
            f"{queue} última={temp} {hum}"
        )


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


# -- adaptador de publicación a S3 --------------------------------------
# El worker es agnóstico al transporte: le pasamos este callable que sabe
# convertir un lote de Reading en un objeto S3. Mañana, IoT Core tendría el suyo.


def s3_publish(uploader: S3Uploader, readings: list[Reading]) -> str:
    """Escribe el lote a un JSONL temporal y lo sube a S3. Devuelve la clave."""
    # Particiona por el momento de encolado de la 1ª lectura del lote.
    batch_start = datetime.fromisoformat(readings[0].created_at)
    batch_id = readings[0].id
    with tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8"
    ) as tf:
        for r in readings:
            tf.write(json.dumps(r.payload, separators=(",", ":")) + "\n")
        tmp_path = Path(tf.name)
    try:
        return uploader.upload(tmp_path, batch_start, batch_id=batch_id)
    finally:
        tmp_path.unlink(missing_ok=True)


def _apply_outcome(outcome: DrainOutcome, stats: Stats, drain_interval: int) -> None:
    if outcome.uploaded_batches:
        stats.uploaded_batches += outcome.uploaded_batches
        stats.uploaded_records += outcome.uploaded_records
        log.info(
            "Subidas %d lecturas en %d lote(s)",
            outcome.uploaded_records,
            outcome.uploaded_batches,
        )
    if outcome.failed:
        stats.failed_uploads += 1
        if outcome.transient:
            log.warning(
                "Subida falló (transitorio: %s); lote de vuelta a pending, "
                "reintento en ~%ds",
                outcome.error,
                drain_interval,
            )
        else:
            log.error(
                "Subida falló (permanente: %s); %d lectura(s) → dead-letter",
                outcome.error,
                outcome.dead,
            )


def run_uploader_thread(
    store: SqliteStore,
    publish,
    batch_size: int,
    drain_interval: int,
    stats: Stats,
    stop_event: threading.Event,
) -> None:
    """Loop del hilo publicador: drena la cola cada `drain_interval` segundos."""
    log.info(
        "Hilo publicador arrancado (lote≤%d, intervalo=%ds)",
        batch_size,
        drain_interval,
    )
    while not stop_event.is_set():
        outcome = drain_once(
            store, publish, batch_size, should_stop=stop_event.is_set
        )
        _apply_outcome(outcome, stats, drain_interval)
        # Espera interrumpible: despierta al instante si llega la señal de parada.
        stop_event.wait(drain_interval)
    log.info("Hilo publicador detenido")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="ESP32 → S3 bronze bridge")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Encola en SQLite pero NO sube a S3 (no arranca el hilo publicador)",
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
    drain_interval = int(os.environ.get("BATCH_SECONDS", "60"))
    batch_max_records = int(os.environ.get("BATCH_MAX_RECORDS", "500"))
    max_retries = int(os.environ.get("MAX_RETRIES", "5"))

    # La cola persistente: se crea/abre antes que nada para no perder lecturas.
    store = SqliteStore(DB_PATH, max_retries=max_retries)
    requeued = store.requeue_inflight()
    if requeued:
        log.info(
            "Recuperadas %d lecturas 'inflight' de una corrida anterior → pending",
            requeued,
        )

    publish = None
    if not args.dry_run:
        bucket = os.environ.get("S3_BUCKET", "").strip()
        if not bucket or bucket.endswith("CAMBIAME"):
            log.error(
                "S3_BUCKET no está configurado en .env. Aborta "
                "(usa --dry-run para probar sin AWS)."
            )
            store.close()
            return 2
        uploader = S3Uploader(
            bucket=bucket,
            prefix=os.environ.get("S3_PREFIX", "bronze/dht22"),
            region=os.environ.get("AWS_REGION", "us-east-1"),
            device_id=device_id,
        )
        publish = partial(s3_publish, uploader)
        log.info("S3 destino: s3://%s/%s/", bucket, uploader.prefix)
    else:
        log.info("Corriendo en --dry-run: encolo en %s pero NO subo a S3", DB_PATH.name)

    stats = Stats()
    stop_event = threading.Event()

    def _shutdown(_signum, _frame):
        log.info("Señal recibida; cerrando ordenadamente…")
        stop_event.set()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    log.info("Abriendo serial %s @ %d baud…", serial_port, baud_rate)
    try:
        ser = serial.Serial(serial_port, baud_rate, timeout=1)
    except serial.SerialException as exc:
        log.error("No pude abrir %s: %s", serial_port, exc)
        store.close()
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

    # Arranca el hilo publicador (salvo en dry-run). daemon=True: si el proceso
    # muere, no bloquea la salida; las filas inflight se recuperan al reiniciar.
    uploader_thread: threading.Thread | None = None
    if publish is not None:
        uploader_thread = threading.Thread(
            target=run_uploader_thread,
            args=(store, publish, batch_max_records, drain_interval, stats, stop_event),
            name="uploader",
            daemon=True,
        )
        uploader_thread.start()

    last_stats_print = time.monotonic()

    try:
        with ser:
            while not stop_event.is_set():
                raw = ser.readline().decode("utf-8", errors="replace")
                if raw:
                    stats.received += 1
                    result = validate_line(raw)
                    if result.ok and result.record is not None:
                        record = result.record
                        record["device_id"] = device_id
                        # ingest_ts en el host para luego medir lag end-to-end en silver.
                        record["ingest_ts_ms"] = int(time.time() * 1000)
                        store.enqueue(record)
                        stats.valid += 1
                        stats.last_temp = float(record["temperature_c"])
                        stats.last_humidity = float(record["humidity_pct"])
                    else:
                        stats.invalid += 1
                        log.debug("Línea inválida: %s", result.reason)

                if time.monotonic() - last_stats_print > 10:
                    log.info(stats.line(store.counts()))
                    last_stats_print = time.monotonic()
    finally:
        stop_event.set()
        if uploader_thread is not None:
            # Le damos un margen para terminar un drenado en curso.
            uploader_thread.join(timeout=10)
            if uploader_thread.is_alive():
                log.warning(
                    "El hilo publicador no terminó a tiempo; sus filas quedan "
                    "'inflight' y se recuperan al reiniciar."
                )
        log.info("Final %s", stats.line(store.counts()))
        store.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
