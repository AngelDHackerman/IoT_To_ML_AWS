# Test de resiliencia store-and-forward (#1.2)

**Objetivo (DoD #1.2):** simular un *outage* (cortar credenciales / red) y un
*crash* del proceso, y verificar **cero pérdida** de lecturas y que el
*dead-letter* no atasca la cola.

**Fecha:** 2026-06-19 · **Componentes probados:** `sqlite_store.py`,
`uploader_worker.py`, `bridge.py` (los reales, sin mocks de la lógica de cola).

---

## 1. Diseño que se valida

Cada lectura validada se **persiste en SQLite (`data/buffer.db`) antes** de
intentar subirla. Un hilo publicador reclama lotes y los sube:

```
pending ──claim_batch()──► inflight ──┬─ mark_uploaded() ──► (borrada, ya está en S3)
                                       └─ fallo ─┬─ transitorio ─► requeue_inflight() (sin penalizar)
                                                 └─ permanente  ─► mark_failed() ─► dead (tras max_retries)
```

- **Outage** (sin red / credenciales cortadas) → fallo **transitorio**: el lote
  vuelve a `pending` **sin** consumir reintentos → sobrevive a outages de
  cualquier duración.
- **Crash** (kill -9) a media subida → las filas quedan `inflight`; al reabrir
  el DB, `requeue_inflight()` las devuelve a `pending`. WAL + `synchronous=NORMAL`
  garantizan que el archivo no se corrompe ante corte abrupto.
- **Veneno** (fallo permanente del destino) → `mark_failed()` lo lleva a `dead`
  tras `max_retries`; deja de reclamarse y los registros buenos siguen fluyendo.

---

## 2. Test determinista — `host-bridge/resilience_test.py`

Ejercita `SqliteStore` + `uploader_worker.drain_once` reales contra un DB
temporal y un `publish` controlable. Reproducible y sin tocar AWS:

```bash
cd host-bridge && ./venv/bin/python resilience_test.py
```

### Resultado: **TODO PASA ✅**

**Escenario A — outage + crash → cero pérdida** (50 lecturas):

| Momento | `pending` | `inflight` | `dead` | subidas |
|---|---|---|---|---|
| Encoladas | 50 | 0 | 0 | — |
| Tras 5 ciclos en **outage** | 50 | 0 | **0** | 0 |
| Reclamado lote + **kill -9** | 40 | 10 | 0 | — |
| Reinicio + `requeue_inflight()` | **50** | 0 | 0 | — |
| Red recuperada, drenado | **0** | 0 | 0 | **50** |

→ Las 50 lecturas se suben; **0 perdidas**, **0** muertas por el outage.

**Escenario B — dead-letter no atasca la cola** (1 veneno + 5 buenas, `max_retries=3`):

| Resultado | Valor |
|---|---|
| Veneno → `dead` | 1 |
| `pending` final | **0** (cola no atascada) |
| Buenas subidas | **5 / 5** |

→ El registro veneno acaba en dead-letter y los 5 buenos detrás de él se suben igual.

---

## 3. Test real end-to-end — bridge + ESP32 + S3 reales

Con el binario real del bridge, el ESP32 transmitiendo, y S3 real. El *outage*
se simula apuntando el endpoint S3 a un puerto muerto
(`AWS_ENDPOINT_URL_S3=http://127.0.0.1:1` → `EndpointConnectionError`), y el
*crash* con `timeout -s KILL` (envía `SIGKILL` = kill -9).

```bash
# Fase 1 — outage + crash
AWS_ENDPOINT_URL_S3=http://127.0.0.1:1 timeout -s KILL 12 ./venv/bin/python bridge.py
# Fase 2 — recuperación
timeout 14 ./venv/bin/python bridge.py
```

### Conteos antes/después

| Momento | `buffer.db` | Objetos en S3 |
|---|---|---|
| **Baseline** (C0) | 3 pending | 13 |
| Tras **outage + SIGKILL** (Fase 1) | **7 pending**, 0 inflight | 13 (nada subido en outage) |
| Tras **recuperación** (Fase 2) | 4 pending (lecturas nuevas) | **15** |

Log relevante de la Fase 1 (outage detectado y manejado):

```
WARNING bridge: Subida falló (transitorio: EndpointConnectionError);
                lote de vuelta a pending, reintento en ~60s
```

Log de la Fase 2 (drenado del backlog):

```
INFO bridge: Subidas 8 lecturas en 2 lote(s)
```

### Verificación de cero pérdida

Las **7 lecturas** que estaban en `buffer.db` en el instante del `SIGKILL`
(3 previas + 4 capturadas durante el outage) **sobrevivieron al crash** y se
subieron íntegras al recuperar la red (lote de 875 bytes en
`s3://…/dt=2026-06-20/hh=01/…-10.jsonl`). Nada quedó `inflight` huérfano ni se
perdió: WAL preservó la cola pese al corte abrupto.

---

## 4. Conclusión

| Garantía DoD | Estado |
|---|---|
| Outage no pierde datos | ✅ (transitorio → requeue sin penalizar) |
| Crash (kill -9) a media subida no pierde datos | ✅ (`requeue_inflight` + WAL) |
| Dead-letter no atasca la cola | ✅ (veneno → `dead`, buenos fluyen) |

**Fase 1 (#1.1 + #1.2) cerrada:** el bridge persiste en `data/buffer.db` y es
resiliente a outages y crashes. Reproducir: `python resilience_test.py`.
