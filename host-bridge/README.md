# host-bridge

Bridge de **Fase 1** del pipeline `IoT_to_ML`:

```
DHT22 ──► ESP32 ──USB serial──► host-bridge (este) ──► S3 bronze
                                                            │
                                                            └──► silver/gold (más adelante)
```

Lee líneas JSON del ESP32 por `/dev/ttyS7`, valida, acumula en un buffer JSONL
local, y cada ~60 s rota el buffer y lo sube a S3 con particionado Hive-style
listo para Athena/Glue:

```
s3://<bucket>/bronze/dht22/dt=2026-05-19/hh=14/esp32-dht22-01-1747663200000.jsonl
```

Si la subida falla, el archivo queda en `data/pending/` y se reintenta al
siguiente ciclo (y al reiniciar el proceso).

---

## Setup (una sola vez)

### 1. Flashear el firmware al ESP32

Desde la raíz del repo, en WSL:

```bash
cd esp32-firmware
# Si no tienes PlatformIO core instalado en esta venv:
python -m venv venv && source venv/bin/activate && pip install platformio
# (si ya lo tienes, solo: source venv/bin/activate)

pio run                 # compila
pio run -t upload       # sube al ESP32 vía /dev/ttyS7
pio device monitor      # ver el JSON en vivo (Ctrl+] para salir)
```

Deberías ver líneas como:
```
{"temperature_c":24.30,"humidity_pct":56.40,"timestamp_ms":12345}
```

Si el puerto no es `/dev/ttyS7`, edita [esp32-firmware/platformio.ini](../esp32-firmware/platformio.ini).

### 2. Configurar AWS

Ver [SETUP_AWS.md](SETUP_AWS.md) — bucket S3, IAM user con política mínima, `aws configure`.

### 3. Instalar dependencias del bridge

```bash
cd host-bridge
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edita .env con tu S3_BUCKET y AWS_REGION
```

---

## Correr el bridge

```bash
source venv/bin/activate
python bridge.py
```

Salida típica:
```
2026-05-19T14:00:01 INFO bridge: S3 destino: s3://iot-to-ml-bronze-xyz/bronze/dht22/
2026-05-19T14:00:01 INFO bridge: Abriendo serial /dev/ttyS7 @ 115200 baud…
2026-05-19T14:00:11 INFO bridge: [stats] recibidas=5 válidas=5 inválidas=0 subidas=0 fallos_upload=0 última=24.30°C 56.40%
2026-05-19T14:01:01 INFO bridge: Rotado batch (30 registros en 60.0s) → batch-20260519T140001Z.jsonl
2026-05-19T14:01:02 INFO bridge: Subido batch-20260519T140001Z.jsonl → s3://iot-to-ml-bronze-xyz/bronze/dht22/dt=2026-05-19/hh=14/esp32-dht22-01-1747663261000.jsonl
```

`Ctrl+C` cierra ordenadamente: rota el buffer actual a `pending/` y lo sube
antes de salir.

### Probar sin AWS (modo dry-run)

```bash
python bridge.py --dry-run
```

No sube nada; solo valida y deja batches en `data/pending/`. Útil para
verificar primero que el ESP32 está emitiendo bien antes de tocar AWS.

---

## Formato del registro subido

Cada línea de los `.jsonl` en S3:

```json
{"temperature_c":24.30,"humidity_pct":56.40,"timestamp_ms":12345,"device_id":"esp32-dht22-01","ingest_ts_ms":1747663261042}
```

Campos añadidos por el bridge:
- `device_id` — viene de `.env`. Necesario cuando haya múltiples sensores.
- `ingest_ts_ms` — timestamp del host al recibir. Junto con `timestamp_ms`
  del firmware permite medir lag end-to-end en la capa silver.

---

## Validación

`validator.py` rechaza:
- líneas vacías o no-JSON
- payloads `{"error": "..."}` del firmware (DHT22 timeout)
- campos faltantes
- temperatura fuera de [-40, 80] °C (rango DHT22)
- humedad fuera de [0, 100] %

Las inválidas se cuentan pero **no** se suben. Si necesitas conservarlas para
debugging del sensor, ese es el momento de añadir una capa `reject/` aparte.

---

## Layout en disco

```
host-bridge/
├── bridge.py            # loop principal
├── validator.py         # parsing + rangos físicos
├── s3_uploader.py       # particionado Hive + upload
├── requirements.txt
├── .env.example
├── SETUP_AWS.md
├── README.md
└── data/                # ignorado por git
    ├── buffer-current.jsonl    # batch en construcción
    └── pending/                # batches rotados aún no subidos
```
