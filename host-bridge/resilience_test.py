"""Test de resiliencia del store-and-forward (roadmap #1.2).

Ejercita la lógica de producción real (`SqliteStore` + `uploader_worker.drain_once`)
contra un DB SQLite temporal y un `publish` controlable, sin tocar el buffer real
ni S3. Demuestra dos garantías:

  A. Outage + crash → CERO pérdida.
     - Outage (sin red / credenciales cortadas): el lote vuelve a `pending` sin
       penalización; nada muere por más que dure el outage.
     - Crash a media subida (kill -9): las filas `inflight` se recuperan al
       reabrir el DB (`requeue_inflight`).

  B. Dead-letter NO atasca la cola.
     - Un registro "veneno" (fallo permanente) va a `dead` tras `max_retries` y
       deja de reclamarse; los registros buenos detrás de él se suben igual.

Uso:  python resilience_test.py        (sale 0 si todo pasa, 1 si algo falla)
"""

from __future__ import annotations

import sys
import tempfile
from itertools import cycle
from pathlib import Path

from botocore.exceptions import ClientError, EndpointConnectionError

from sqlite_store import SqliteStore
from uploader_worker import drain_once, is_transient


# -- helpers para fabricar errores realistas de boto3 --------------------

def _client_error(code: str, status: int) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "simulado"},
         "ResponseMetadata": {"HTTPStatusCode": status}},
        "PutObject",
    )


# "Sin red" y "credenciales cortadas" → ambos transitorios (recuperables).
TRANSIENT_ERRORS = [
    EndpointConnectionError(endpoint_url="http://127.0.0.1:1"),
    _client_error("AccessDenied", 403),
]
# Destino rechaza el lote de forma definitiva → permanente.
PERMANENT_ERROR = _client_error("InvalidRequest", 400)


def _reading(i: int, **extra) -> dict:
    rec = {
        "device_id": "test-device",
        "temperature_c": 20.0,
        "humidity_pct": 50.0,
        "timestamp_ms": i,
        "ingest_ts_ms": 1_000_000 + i,
    }
    rec.update(extra)
    return rec


def _check(label: str, cond: bool) -> bool:
    print(f"   [{'PASS' if cond else 'FAIL'}] {label}")
    return cond


# -- Escenario A: outage + crash → cero pérdida --------------------------

def scenario_a() -> bool:
    N = 50
    print("\n=== Escenario A — outage + crash → cero pérdida ===")
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "a.db"

        store = SqliteStore(db)
        for i in range(N):
            store.enqueue(_reading(i))
        print(f"   encoladas {N} lecturas → {store.counts()}")
        ok &= _check("antes: pending == 50", store.pending_count() == N)

        # --- 1) OUTAGE: publish siempre falla transitorio, 5 ciclos ---
        errs = cycle(TRANSIENT_ERRORS)

        def publish_offline(_batch):
            raise next(errs)

        for _ in range(5):
            out = drain_once(store, publish_offline, batch_size=10)
            assert out.failed and out.transient
        c = store.counts()
        print(f"   tras 5 ciclos en OUTAGE → {c}")
        ok &= _check("outage: pending sigue 50 (nada subido)", c.get("pending") == N)
        ok &= _check("outage: dead == 0 (transitorio no penaliza)", c.get("dead", 0) == 0)

        # --- 2) CRASH a media subida: reclama (inflight) y "muere" ---
        claimed = store.claim_batch(10)
        mid = store.counts()
        print(f"   reclamado lote de {len(claimed)} (inflight) y simulo kill -9 → {mid}")
        store.close()  # proceso muere SIN marcar el resultado

        # --- 3) REINICIO: reabrir DB y recuperar inflight ---
        store = SqliteStore(db)
        requeued = store.requeue_inflight()
        c = store.counts()
        print(f"   reinicio: requeue_inflight() recuperó {requeued} → {c}")
        ok &= _check("crash: requeue recuperó 10", requeued == 10)
        ok &= _check("crash: pending de vuelta a 50 (cero pérdida)", c.get("pending") == N)

        # --- 4) RECUPERACIÓN: vuelve la red, drena todo ---
        uploaded = {"n": 0}

        def publish_online(batch):
            uploaded["n"] += len(batch)
            return "s3://fake/ok"

        out = drain_once(store, publish_online, batch_size=10)
        final = store.counts()
        print(f"   recuperada la red: subidas {uploaded['n']} → cola final {final}")
        ok &= _check("recuperación: subidas == 50", uploaded["n"] == N)
        ok &= _check("recuperación: cola vacía (0 filas)", sum(final.values()) == 0)
        store.close()
    return ok


# -- Escenario B: dead-letter no atasca la cola --------------------------

def scenario_b() -> bool:
    M_GOOD = 5
    MAX_RETRIES = 3
    print("\n=== Escenario B — dead-letter no atasca la cola ===")
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "b.db"
        store = SqliteStore(db, max_retries=MAX_RETRIES)

        # Veneno PRIMERO (id más bajo = se reclama antes en FIFO), luego buenos.
        poison_id = store.enqueue(_reading(0, poison=True))
        for i in range(1, M_GOOD + 1):
            store.enqueue(_reading(i))
        print(f"   encolado: 1 veneno (id={poison_id}) + {M_GOOD} buenos → {store.counts()}")

        uploaded = {"n": 0}

        # batch_size=1: cada lectura es su propio lote, así el veneno no arrastra
        # a los buenos en el mismo archivo (modela el camino por-mensaje futuro).
        def publish(batch):
            r = batch[0]
            if r.payload.get("poison"):
                raise PERMANENT_ERROR
            uploaded["n"] += 1
            return "s3://fake/ok"

        # Drena hasta que la cola se asiente (el veneno tarda max_retries ciclos).
        for _ in range(MAX_RETRIES + M_GOOD + 2):
            drain_once(store, publish, batch_size=1)
            if store.pending_count() == 0:
                break

        c = store.counts()
        print(f"   tras drenar: subidos {uploaded['n']} buenos → cola final {c}")
        ok &= _check("veneno → dead == 1", c.get("dead", 0) == 1)
        ok &= _check("pending == 0 (la cola NO quedó atascada)", c.get("pending", 0) == 0)
        ok &= _check(f"los {M_GOOD} buenos se subieron", uploaded["n"] == M_GOOD)
        store.close()
    return ok


def main() -> int:
    print("Test de resiliencia store-and-forward (#1.2)")

    # Sanity: la clasificación de errores es la que esperamos.
    print("\n=== Sanity — clasificación de errores ===")
    cls_ok = True
    cls_ok &= _check("EndpointConnectionError → transitorio", is_transient(TRANSIENT_ERRORS[0]))
    cls_ok &= _check("AccessDenied (cred. cortadas) → transitorio", is_transient(TRANSIENT_ERRORS[1]))
    cls_ok &= _check("InvalidRequest 400 → permanente", not is_transient(PERMANENT_ERROR))

    a = scenario_a()
    b = scenario_b()

    print("\n" + "=" * 55)
    all_ok = cls_ok and a and b
    print(f"RESULTADO: {'TODO PASA ✅' if all_ok else 'HUBO FALLOS ❌'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
