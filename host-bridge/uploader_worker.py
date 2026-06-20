"""Worker publicador: drena la cola SQLite y publica lotes.

Es agnóstico al transporte de salida: recibe un callable `publish(readings)`
que sube/publica un lote y devuelve algo (p.ej. la clave S3) o lanza excepción.
Hoy lo usa el bridge con S3; mañana, el mismo worker servirá para IoT Core.

Política de fallos (clave para la tolerancia a fallos del pipeline):

  - **Transitorio** (sin red, timeout, throttling, 5xx, credenciales cortadas):
    no es culpa del dato. Se devuelve el lote a `pending` SIN incrementar el
    contador de reintentos (`requeue_inflight`) y se reintenta indefinidamente.
    Garantiza CERO pérdida ante un outage de cualquier duración.

  - **Permanente** (el destino rechaza el lote de forma definitiva): se penaliza
    con `mark_failed` (retry++). Tras `max_retries` la fila va a `dead` y deja de
    reclamarse, así un registro "veneno" no atasca la cola.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Protocol

from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    PartialCredentialsError,
    ReadTimeoutError,
)

log = logging.getLogger(__name__)

# Códigos de error de S3/STS que son recuperables: reintentar tiene sentido.
# Las credenciales inválidas/denegadas se tratan como transitorias a propósito:
# el outage del DoD #1.2 es "cortar credenciales", y se recupera al restaurarlas.
TRANSIENT_CLIENT_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "RequestTimeout",
        "RequestTimeTooSkewed",
        "RequestExpired",
        "InternalError",
        "ServiceUnavailable",
        "SlowDown",
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "AccessDenied",
        "ExpiredToken",
        "ExpiredTokenException",
        "TokenRefreshRequired",
    }
)


class _StoreLike(Protocol):
    def claim_batch(self, limit: int) -> list: ...
    def mark_uploaded(self, ids: list[int]) -> int: ...
    def mark_failed(self, ids: list[int]) -> int: ...
    def requeue_inflight(self) -> int: ...


def is_transient(exc: BaseException) -> bool:
    """¿El fallo es recuperable reintentando (no culpa del dato)?"""
    if isinstance(
        exc,
        (
            EndpointConnectionError,
            ConnectTimeoutError,
            ReadTimeoutError,
            ConnectionClosedError,
            NoCredentialsError,
            PartialCredentialsError,
        ),
    ):
        return True
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in TRANSIENT_CLIENT_CODES:
            return True
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return bool(status and 500 <= int(status) < 600)
    # Errores de red de bajo nivel (socket caído, DNS) → recuperables.
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    # Otros BotoCoreError sin clasificar: ser conservadores y reintentar.
    if isinstance(exc, BotoCoreError):
        return True
    return False


def _error_label(exc: BaseException) -> str:
    if isinstance(exc, ClientError):
        return exc.response.get("Error", {}).get("Code", exc.__class__.__name__)
    return exc.__class__.__name__


@dataclass
class DrainOutcome:
    """Resultado de un ciclo de drenado."""

    uploaded_batches: int = 0
    uploaded_records: int = 0
    failed: bool = False
    transient: bool = False
    dead: int = 0
    error: str | None = None


def drain_once(
    store: _StoreLike,
    publish: Callable[[list], object],
    batch_size: int,
    should_stop: Callable[[], bool] = lambda: False,
) -> DrainOutcome:
    """Reclama y publica lotes hasta vaciar `pending`, parar, o fallar.

    Al primer fallo corta el ciclo (para hacer back-off fuera): si es transitorio
    devuelve el lote a pending sin penalizar; si es permanente lo penaliza.
    """
    out = DrainOutcome()
    while not should_stop():
        batch = store.claim_batch(batch_size)
        if not batch:
            break
        ids = [r.id for r in batch]
        try:
            publish(batch)
        except Exception as exc:  # noqa: BLE001 — clasificamos abajo
            out.failed = True
            out.transient = is_transient(exc)
            out.error = _error_label(exc)
            if out.transient:
                # Sin penalizar: el dato no tiene la culpa del outage.
                store.requeue_inflight()
            else:
                out.dead += store.mark_failed(ids)
            break
        store.mark_uploaded(ids)
        out.uploaded_batches += 1
        out.uploaded_records += len(batch)
    return out
