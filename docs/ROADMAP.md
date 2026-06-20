# Roadmap — IoT_to_ML

Proyecto de portafolio MLOps: pipeline edge-to-cloud con detección de anomalías en sensores.

**Estado hoy (2026-06-19):** firmware flasheado ✅ · lectura serial→JSON ✅ · AWS bronze aprovisionado + Terraform ✅ · ingesta serial→S3 real ✅ (#0.1, #0.2) · `sqlite_store.py` integrado en `bridge.py` + test de resiliencia ✅ (#1.1, #1.2) · silver/gold/ML ❌

> Siguiente: **Lista 2** (WiFi/MQTT). Ver `docs/resilience_test_1_2.md` para la evidencia de tolerancia a fallos.

---

## Lista 0 — Cerrar Fase 1 (ingesta serial → S3 real)

- **`#0.1` Aprovisionar AWS para bronze**
  Crear bucket S3, IAM user `iot-to-ml-bridge` con política mínima, `aws configure`.
  _DoD: smoke-test `aws s3 cp` pasa; `.env` con `S3_BUCKET` real._

- **`#0.2` Correr bridge contra S3 real (no dry-run)**
  Ejecutar `python bridge.py` y verificar objetos en `s3://.../bronze/dht22/dt=.../hh=.../`.
  _DoD: al menos 1 archivo `.jsonl` en S3 con lecturas reales del DHT22._

---

## Lista 1 — Integrar SQLite store-and-forward

- **`#1.1` Cablear `sqlite_store.py` dentro de `bridge.py`**
  Reemplazar buffer JSONL plano por: `validate → store.enqueue()`. Hilo aparte: `claim_batch() → upload → mark_uploaded()/mark_failed()`. Llamar `requeue_inflight()` al arrancar.
  _DoD: el bridge persiste en `data/buffer.db`; kill -9 no pierde registros._

- **`#1.2` Test de resiliencia (kill -9 + sin red)**
  Simular outage y crash; verificar cero pérdida y que dead-letter no atasca la cola.
  _DoD: documento corto con conteos antes/después._

---

## Lista 2 — Migración a WiFi / MQTT

- **`#2.1` Firmware ESP32: WiFi + MQTT**
  Añadir `WiFi.h` + `PubSubClient`; publicar JSON a topic `sensors/<device>/dht22`.
  _DoD: ESP32 publica a Mosquitto local sin USB._

- **`#2.2` Instalar Mosquitto local**
  Broker en Linux Mint con auth básica.
  _DoD: `mosquitto_sub -t 'sensors/#'` muestra las lecturas._

- **`#2.3` `mqtt_subscriber.py` → `enqueue()`**
  Suscriptor que reemplaza lectura serial y mete lecturas en SQLite store.
  _DoD: flujo ESP32→WiFi→Mosquitto→SQLite sin cable._

- **`#2.4` `iot_core_publisher.py` (AWS IoT Core)**
  Publicador TLS/X.509; crear Thing, certificados, policy.
  _DoD: mensajes visibles en MQTT test client de IoT Core._

- **`#2.5` IoT Core → Kinesis Firehose → S3**
  Regla IoT que enruta a Firehose; Firehose escribe a bronze.
  _DoD: objetos en bronze generados por el path gestionado (sin boto3 manual)._

---

## Lista 3 — Capa Silver (calidad + estructura)

- **`#3.1` Glue Crawler + tabla bronze en Glue Catalog**
  _DoD: tabla queryable en Athena sobre bronze._

- **`#3.2` Job Glue/Spark bronze→silver**
  Dedup, tipado, parsear timestamps, calcular lag end-to-end; escribir Parquet particionado.
  _DoD: tabla silver en Parquet consultable en Athena._

- **`#3.3` Validación de datos (Great Expectations / pydantic)**
  Checks de rango y nulidad como gate de calidad.
  _DoD: reporte de expectativas versionado._

---

## Lista 4 — Capa Gold (features / agregados)

- **`#4.1` Agregados gold (ventanas horarias/diarias)**
  Min/max/avg, rolling windows, listo para análisis y features.
  _DoD: tabla gold en Athena + 1 query de ejemplo._

- **`#4.2` Feature set para ML**
  Features de serie temporal: lags, medias móviles, hora-del-día, delta entre lecturas consecutivas.
  _DoD: dataset de features reproducible (script + tabla)._

---

## Lista 5 — ML / MLOps core: Detección de Anomalías

- **`#5.1` EDA + definir qué es una "anomalía"**
  Explorar distribuciones de temperatura y humedad reales del DHT22 capturado en bronze/silver.
  Definir tipos de anomalía a detectar: spike puntual, drift lento, sensor muerto (NaN stream), lectura físicamente imposible.
  _DoD: notebook con histogramas, series temporales, y 3+ tipos de anomalía documentados con ejemplos reales o sintéticos._

- **`#5.2` Generar dataset de anomalías etiquetado (semi-supervisado)**
  Inyectar anomalías sintéticas en el dataset real (spikes, ruido, flatlines) usando scripts reproducibles.
  _DoD: dataset `gold_anomaly_labeled` con columna `is_anomaly` + `anomaly_type`; script de inyección versionado._

- **`#5.3` Baseline con reglas estadísticas (Z-score / IQR)**
  Implementar detector de umbral estadístico como baseline. Evaluar precision/recall contra el dataset etiquetado.
  _DoD: métricas baseline en MLflow; código en `models/baseline_statistical.py`._

- **`#5.4` Modelo de ML: Isolation Forest o Autoencoder LSTM**
  Entrenar con MLflow tracking (params, métricas, artefactos). Comparar contra baseline.
  Isolation Forest para anomalías puntuales; Autoencoder LSTM si se quiere capturar patrones temporales.
  _DoD: ≥3 runs en MLflow; modelo supera baseline en F1._

- **`#5.5` Model Registry + promoción a Production**
  Registrar el mejor modelo en MLflow Registry con stages (Staging → Production).
  _DoD: modelo versionado promovido a "Production" con notas de evaluación._

- **`#5.6` Serving: inferencia por batch en la capa gold**
  Job que corre periódicamente sobre nuevas lecturas gold, aplica el modelo y escribe resultados a tabla `gold_anomaly_scores`.
  _DoD: tabla con `anomaly_score` + `is_anomaly` actualizada en cada ciclo; query de Athena verifica._

- **`#5.7` Alerta operacional**
  Si el score supera umbral → notificación (SNS email o Slack webhook).
  _DoD: mail/mensaje recibido al inyectar una anomalía de prueba en el pipeline real._

- **`#5.8` Monitoreo de data drift (Evidently)**
  Detectar si la distribución de las lecturas del sensor cambia con el tiempo (el sensor se degrada, el ambiente cambia de estación, etc.).
  _DoD: reporte HTML de Evidently generado periódicamente; una métrica de drift en CloudWatch/Grafana._

---

## Lista 6 — Infra como código + CI/CD + Observabilidad

- **`#6.1` Terraform para todo AWS**
  Bucket, IAM, IoT Core, Firehose, Glue, SNS.
  _DoD: `terraform apply` reconstruye el stack desde cero._

- **`#6.2` CI/CD con GitHub Actions**
  Lint, tests, deploy de IaC y del bridge en cada push.
  _DoD: pipeline verde en main._

- **`#6.3` Tests unitarios**
  Cubrir `validator`, `sqlite_store`, transforms silver, detector de anomalías.
  _DoD: `pytest` corriendo en CI con cobertura razonable._

- **`#6.4` Observabilidad**
  Dashboard (CloudWatch o Grafana): lag de ingesta, profundidad de cola SQLite, tasa de anomalías detectadas, costos AWS.
  _DoD: 1 dashboard con las 4 métricas clave._

---

## Lista 7 — Portafolio / documentación

- **`#7.1` README con diagrama de arquitectura** (edge→bronze→silver→gold→ML→alertas)
- **`#7.2` Diagrama de costos AWS** y cómo mantenerlo en free-tier
- **`#7.3` Blog post / writeup** del proyecto end-to-end
- **`#7.4` Demo grabada** (GIF/video) del flujo completo: sensor → anomalía detectada → alerta

---

## Orden recomendado

```
#0.1 → #0.2 → #1.1 → #1.2   ← end-to-end funcionando (demostrable)
  → #2.x                      ← migración a WiFi/MQTT
  → #3.x → #4.x               ← medallion bronze→silver→gold
  → #5.1 → #5.2 → #5.3        ← ML: EDA, dataset, baseline
  → #5.4 → #5.5 → #5.6        ← modelo, registry, serving
  → #5.7 → #5.8               ← alertas y drift monitoring
  → #6.x → #7.x               ← IaC, CI/CD, portafolio
```
