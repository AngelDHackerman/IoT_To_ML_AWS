"""Buffer store-and-forward respaldado por SQLite.

Es el corazón de la tolerancia a fallos del bridge: cada lectura validada se
*encola* en una tabla local antes de intentar enviarla a AWS. Si no hay
conectividad (o AWS rechaza), la lectura sobrevive en disco hasta que se logre
subir. Es agnóstico al transporte:

    productor (serial / MQTT)  ──enqueue()──►  [ SQLite ]  ──claim_batch()──►  publicador (S3 / IoT Core)

Ciclo de vida de cada fila (`status`):

    pending ──claim_batch()──► inflight ──┬─ mark_uploaded() ──► (borrada)
                                          └─ mark_failed()   ──► pending (retry++)
                                                                  └─ si retry >= max ──► dead

`dead` es la dead-letter: filas que fallaron demasiadas veces. Se conservan
para inspección manual y **no** vuelven a la cola, así un registro "veneno"
(p.ej. payload que IoT Core rechaza siempre) no atasca el flujo.

Garantías de crash-safety:
- WAL + synchronous=NORMAL: sobrevive a corte de luz sin corromper el archivo.
- `requeue_inflight()` al arrancar: si el proceso muere a mitad de una subida,
  las filas que quedaron `inflight` vuelven a `pending` y se reintentan.
- Una sola conexión protegida por Lock: seguro para el patrón multi-hilo
  (hilo que ingiere + hilo que publica) a las tasas de un puñado de sensores.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 5


@dataclass
class Reading:
    """Una lectura encolada, tal como la devuelve `claim_batch()`."""

    id: int
    device_id: str
    payload: dict
    retry_count: int
    created_at: str  # ISO-8601 UTC


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class SqliteStore:
    def __init__(self, db_path: Path | str, max_retries: int = DEFAULT_MAX_RETRIES):
        self.db_path = Path(db_path)
        self.max_retries = max_retries
        self._lock = threading.Lock()

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: compartimos la conexión entre hilos, pero
        # serializamos todo acceso con self._lock (sqlite no es thread-safe a
        # nivel de objeto Connection, sí a nivel de archivo).
        self._conn = sqlite3.connect(
            self.db_path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self._migrate()

    # -- setup -----------------------------------------------------------

    def _configure(self) -> None:
        # WAL: lecturas concurrentes con la escritura y mucho más resistente a
        # cortes de energía que el rollback journal clásico.
        self._conn.execute("PRAGMA journal_mode=WAL")
        # NORMAL es el punto dulce con WAL: fsync en checkpoint, no en cada commit.
        self._conn.execute("PRAGMA synchronous=NORMAL")
        # Si otro acceso tiene el lock, espera hasta 5s antes de fallar.
        self._conn.execute("PRAGMA busy_timeout=5000")

    def _migrate(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS readings (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id       TEXT    NOT NULL,
                payload         TEXT    NOT NULL,          -- JSON de la lectura completa
                status          TEXT    NOT NULL DEFAULT 'pending',
                retry_count     INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT    NOT NULL,          -- ISO-8601 UTC (encolado)
                last_attempt_at TEXT                       -- ISO-8601 UTC (último claim)
            )
            """
        )
        # El publicador siempre busca pending ordenadas por id (FIFO); este
        # índice hace ese barrido O(log n) en vez de full scan.
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_status_id ON readings(status, id)"
        )

    # -- productor -------------------------------------------------------

    def enqueue(self, record: dict) -> int:
        """Encola una lectura validada. Devuelve el id asignado.

        El `record` se guarda íntegro como JSON. Si trae `device_id` se extrae
        a su columna (útil para stats/consultas por dispositivo a escala);
        si no, se marca 'unknown'.
        """
        device_id = str(record.get("device_id", "unknown"))
        payload = json.dumps(record, separators=(",", ":"))
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO readings (device_id, payload, created_at) VALUES (?, ?, ?)",
                (device_id, payload, _utcnow_iso()),
            )
            return int(cur.lastrowid)

    # -- publicador ------------------------------------------------------

    def claim_batch(self, limit: int) -> list[Reading]:
        """Reclama hasta `limit` lecturas pending y las marca inflight.

        Atómico: usa UPDATE ... RETURNING para que el cambio de estado y la
        lectura de las filas reclamadas ocurran en una sola sentencia, evitando
        que dos drains reclamen lo mismo.
        """
        now = _utcnow_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                UPDATE readings
                   SET status='inflight', last_attempt_at=?
                 WHERE id IN (
                       SELECT id FROM readings
                        WHERE status='pending'
                        ORDER BY id ASC
                        LIMIT ?
                 )
             RETURNING id, device_id, payload, retry_count, created_at
                """,
                (now, limit),
            ).fetchall()
        return [
            Reading(
                id=r["id"],
                device_id=r["device_id"],
                payload=json.loads(r["payload"]),
                retry_count=r["retry_count"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def mark_uploaded(self, ids: list[int]) -> int:
        """Confirma subida exitosa: borra las filas (S3 es la fuente de verdad).

        Borrar mantiene la base pequeña en la máquina de 4GB; el contrato es que
        una vez en S3, el dato ya no necesita vivir en el buffer local.
        """
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM readings WHERE id IN ({placeholders})", ids
            )
            return cur.rowcount

    def mark_failed(self, ids: list[int]) -> int:
        """Subida fallida: incrementa retry y devuelve a pending.

        Si con este intento se alcanza `max_retries`, la fila pasa a 'dead'
        (dead-letter) y deja de reintentarse. Devuelve cuántas murieron.
        """
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        with self._lock:
            self._conn.execute(
                f"""
                UPDATE readings
                   SET retry_count = retry_count + 1,
                       status = CASE
                           WHEN retry_count + 1 >= ? THEN 'dead'
                           ELSE 'pending'
                       END
                 WHERE id IN ({placeholders}) AND status='inflight'
                """,
                [self.max_retries, *ids],
            )
            cur = self._conn.execute(
                f"SELECT COUNT(*) AS n FROM readings "
                f"WHERE id IN ({placeholders}) AND status='dead'",
                ids,
            )
            return int(cur.fetchone()["n"])

    # -- recuperación / mantenimiento ------------------------------------

    def requeue_inflight(self) -> int:
        """Devuelve a pending todo lo que quedó inflight (llamar al arrancar).

        Si el proceso murió a mitad de una subida, esas filas habían quedado
        'inflight' y nadie las terminaría; las reincorporamos a la cola.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE readings SET status='pending' WHERE status='inflight'"
            )
            return cur.rowcount

    def counts(self) -> dict[str, int]:
        """Conteo de filas por estado: {'pending': n, 'inflight': n, 'dead': n}."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM readings GROUP BY status"
            ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def pending_count(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM readings WHERE status='pending'"
            ).fetchone()
        return int(row["n"])

    def close(self) -> None:
        with self._lock:
            # Checkpoint para volcar el WAL al archivo principal antes de cerrar.
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.close()
