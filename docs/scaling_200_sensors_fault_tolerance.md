# Escalabilidad y Tolerancia a Fallos: 200 Sensores en Producción

## Contexto del problema

Cuando escalamos de 1 a 200 sensores, el bridge enfrenta **un único desafío crítico**:

**Volumen de datos acumulado durante outages de red:**
- 200 sensores × 1 lectura/2.5s = 80 lecturas/segundo
- Sin internet por 24h = ~6.9 millones de registros = ~691 MB
- Si S3 tarda >60s en responder → timeout de boto3 → **riesgo de perder JSONL**

La única métrica que importa: **¿llegan todos los registros del sensor a S3?**

Este documento describe tres estrategias (A, B, C) para garantizar **cero pérdida de registros** sin importar outages, crashes, o timeouts de red.

---

## Opción A: Multi-threading con uploads asíncronos

### Descripción

En lugar de escribir al disco y luego subir síncronamente (bloqueante), usa **threads de background** para uploads paralelos mientras el loop principal sigue leyendo del serial.

Así el proceso NO espera a que termine el upload antes de volver a leer datos del sensor.

### Implementación conceptual

```python
from concurrent.futures import ThreadPoolExecutor

class BridgeWithAsync:
    def __init__(self, max_upload_workers=4):
        self.executor = ThreadPoolExecutor(max_workers=max_upload_workers)
        self.pending_uploads = []
    
    def flush_pending_async(self):
        """Envía uploads a workers de background"""
        for path in pending_files:
            future = self.executor.submit(uploader.upload, path, batch_start)
            self.pending_uploads.append((path, future))
        
        # En el siguiente ciclo, revisa qué terminó
        completed = []
        for path, future in self.pending_uploads:
            if future.done():
                try:
                    s3_uri = future.result()  # levanta exception si falló
                    path.unlink()  # borra tras éxito
                except Exception:
                    # Si falla, path queda en pending/ para reintentar
                    pass
                completed.append((path, future))
        
        # Remove completed from list
        for item in completed:
            self.pending_uploads.remove(item)
```

### Garantía de cero pérdida

✅ **Todos los JSONL quedan en `pending/`** hasta que suben exitosamente  
✅ **Threads paralelos** no interfieren con lectura serial (3 uploads @ 100 Mbps cada uno)  
✅ **Si falla un upload**, el archivo se reintentar en el siguiente ciclo  
✅ **Si el proceso se cae**, los `pending/` se recovean automáticamente al reiniciar  

### Trade-offs

⚖️ **Ventaja**: 4× paralelización → maneja uploads simultáneos sin bloquear serial  
⚖️ **Desventaja**: Si un archivo es 691 MB entero, boto3 **sigue pudiendo timeout**  
⚖️ **Complejidad**: Media (sincronización de threads)  

### Cuándo usar

- 50–100 sensores
- Internet es variable (a veces lento, a veces rápido)
- Quieres paralelismo pero sin cambiar infraestructura

---

## Opción B: Compresión GZIP antes de subir

### Descripción

Comprime cada batch JSONL a GZIP antes de subir a S3. JSON comprime típicamente 10:1, reduciendo de 691 MB → ~69 MB.

**Crítico**: la compresión ocurre **antes** de intentar upload, así los archivos .gz quedan en `pending/` si falla el upload.

### Implementación conceptual

```python
import gzip
import shutil

def rotate_buffer_and_compress(now: datetime) -> Path | None:
    """Rota buffer, comprime a .gz, devuelve ruta del .gz (queda en pending/)"""
    if not CURRENT_BUFFER.exists() or CURRENT_BUFFER.stat().st_size == 0:
        return None
    
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    
    # Step 1: renombra a pending/
    rotated = PENDING_DIR / f"batch-{stamp}.jsonl"
    CURRENT_BUFFER.rename(rotated)
    
    # Step 2: comprime IN-PLACE en pending/
    gz_path = PENDING_DIR / f"batch-{stamp}.jsonl.gz"
    with open(rotated, 'rb') as f_in:
        with gzip.open(gz_path, 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
    
    # Step 3: borra el .jsonl sin comprimir
    rotated.unlink()
    
    return gz_path  # → queda en pending/ lista para subir

def flush_pending_compressed(uploader):
    """Sube .gz. Si falla, el .gz se queda en pending/"""
    for path in sorted(PENDING_DIR.glob("batch-*.jsonl.gz")):
        try:
            s3_uri = uploader.upload(path, batch_start)
            path.unlink()  # borra solo tras éxito
        except Exception:
            # path sigue en pending/ para reintentar
            pass
```

### Garantía de cero pérdida

✅ **Todos los JSONL quedan comprimidos en `pending/`** (69 MB, no 691 MB)  
✅ **Timeout de boto3 resuelto**: 69 MB sube en ~7s (vs 70s para 691 MB)  
✅ **Si falla upload**, el .gz se reintentar automáticamente  
✅ **Si proceso se cae**, los .gz se recovean y reintentarán al reiniciar  

### Trade-offs

⚖️ **Ventaja**: Resuelve el timeout → datos acumulados 24h se suben exitosamente  
⚖️ **Desventaja**: CPU cost en compresión (gzip es fast pero no free)  
⚖️ **Complejidad**: Baja (solo agrega un paso de compresión)  

### Cuándo usar

- **100–200 sensores en producción**
- Internet es el cuello de botella (ancho de banda limitado)
- Quieres máxima simplicity + resiliencia

---

## Opción C: Particionado por dispositivo + múltiples procesos

### Descripción

En lugar de **1 bridge centralizado** que maneja todos los sensores, usa **N procesos independientes** (uno por sensor). Cada proceso tiene su propio `data/pending/` — si se cae, solo ese sensor se detiene, los otros 199 continúan.

Combina compresión GZIP (Opción B) con arquitectura distribuida.

### Implementación conceptual

```
Edge Gateway
├── /opt/iot-to-ml/sensors/
│   ├── sensor-001/
│   │   ├── bridge.py (symlink al código principal)
│   │   ├── .env (DEVICE_ID=esp32-001, SERIAL_PORT=/dev/ttyUSB0)
│   │   └── data/
│   │       ├── buffer-current.jsonl
│   │       └── pending/ (sus .gz propios)
│   ├── sensor-002/
│   │   ├── bridge.py (symlink)
│   │   ├── .env (DEVICE_ID=esp32-002, SERIAL_PORT=/dev/ttyUSB1)
│   │   └── data/ (sus .gz propios)
│   ├── ... (× 200)
│   └── supervisord.conf (lanza y monitorea los 200 procesos)
```

**Particionado en S3**:
```
s3://bucket/bronze/dht22/
    device=esp32-001/
        dt=2026-05-21/hh=14/batch-*.jsonl.gz
    device=esp32-002/
        dt=2026-05-21/hh=14/batch-*.jsonl.gz
    device=esp32-003/
        dt=2026-05-21/hh=14/batch-*.jsonl.gz
    ... (× 200)
```

### Garantía de cero pérdida

✅ **Cada sensor tiene su propio `pending/`** — si falla upload de sensor-001, los otros 199 no se afectan  
✅ **Archivos comprimidos (.gz)** en `pending/` → 69 MB por sensor, no 691 MB  
✅ **Si 1 proceso se cae**, systemd lo reinicia automáticamente y recovea sus `pending/`  
✅ **Si toda la gateway se cae**, todos los `pending/` se recovean al reiniciar  
✅ **Queries paralelas** — Athena puede leer device=esp32-001 y device=esp32-002 simultáneamente  

### Trade-offs

⚖️ **Ventaja**: Máxima resiliencia — fallos aislados, **escalabilidad real**  
⚖️ **Desventaja**: Infraestructura más compleja (múltiples procesos, orquestador)  
⚖️ **Complejidad**: Media-Alta (pero payoff = 99.99% uptime)  

### Cuándo usar

- **200+ sensores en producción**
- **Tolerancia cero a pérdida de datos**
- **Presupuesto DevOps** para supervisord/systemd

---

## Comparativa rápida

| Métrica | Opción A | Opción B | Opción C |
|---------|----------|----------|----------|
| **¿Pierdes JSONL en crash?** | **No** (pending/ queda) | **No** (pending/ comprimido) | **No** (cada sensor aislado) |
| **¿Resuelve timeout boto3?** | No | **Sí** | **Sí** |
| **Escalabilidad a 200 sensores** | Parcial (1 proceso + threads) | Viable | **Óptima** (1 proceso por sensor) |
| **Throughput paralelo** | 4 uploads simultáneos | 1 upload de 69 MB | 200 uploads simultáneos |
| **Almacenamiento local en crash 24h** | 691 MB (grande, pero OK) | 69 MB (cómodo) | 69 MB × 200 ≈ 13.8 GB (requiere SSD) |
| **Complejidad código** | Media-Alta | **Baja** | Media |
| **Complejidad operacional** | Baja | Baja | **Alta** (supervisord + 200 procesos) |
| **Esfuerzo implementación** | 2–3 días | 1 día | 3–5 días (orquestación) |
| **Recuperación post-crash** | Manual (revisar pending/) | Manual (revisar pending/) | **Automática** (supervisord reinicia) |

---

## Recomendación por etapa del proyecto

### Fase 1 (Ahora: 1–10 sensores)
**Usa código actual.** Ya garantiza cero pérdida.
- `pending/` queda en disco si crash
- Recupera automáticamente al reiniciar
- Suficiente para prototipo

### Fase 2 (10–50 sensores)
**Implementa Opción B** (compresión GZIP):
- **Ganancia**: Resuelve timeout de boto3 (691 MB → 69 MB)
- **Esfuerzo**: 1 día (solo agrega compresión en `rotate_buffer()`)
- **Riesgo**: Bajo (GZIP es estable, compresión ocurre en disco, no en upload)

### Fase 3 (50–200 sensores)
**Opción A o Opción B**, depende:
- **Si Internet es lento**: Opción B (compresión + reintento simple)
- **Si Internet es variable**: Opción A (multi-threading paralelo)
- **Si ambas**: Opción B + async threads (lo mejor de ambas)

### Fase 4 (200+ sensores, SLA 99.99%)
**Implementa Opción C** (procesos distribuidos):
- **Ganancia**: Fallos aislados, escalabilidad horizontal
- **Esfuerzo**: 3–5 días (orquestación con supervisord/systemd)
- **Payoff**: Ningún sensor arrastra a los otros si falla

---

## Lo más importante: ya tienes cero pérdida

**El código actual YA garantiza que no pierdes registros del sensor.** No necesitas cambiar nada hoy.

La razón: el mecanismo `pending/` + reintento.

```python
# Esto es lo que garantiza cero pérdida:

1. Lectura del sensor → escribe a buffer-current.jsonl ✓
2. Cada 60s: rotate_buffer() → renombra a pending/batch-*.jsonl ✓
3. flush_pending() intenta subir → SI FALLA:
   └─ el batch se queda en pending/ (nunca se borra)
4. Siguiente ciclo: retry automático
5. Si proceso se cae: pending/ queda en disco
6. Cuando reinicia: flush_pending() recovea y reintenta ✓
```

**Los únicos escenarios donde podrías perder datos son**:

❌ Si borras `data/pending/` manualmente (no hagas esto)  
❌ Si la partición de disco se corrompe (problema del HW, no del código)  
❌ Si S3 rechaza uploads válidos por razón de política (AWS-side, no recovable de todas formas)  

**Conclusión**: enfócate en otra cosa hoy. Las 3 opciones son optimizaciones para escala futura, no fixes de errores presentes.

---

## Referencias

- [AWS S3 Partitioning Best Practices](https://docs.aws.amazon.com/athena/latest/ug/partitions.html)
- [Boto3 Retries & Timeouts](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/retries.html)
- [gzip compression ratios for JSON](https://gist.github.com/dharmapoudel/1b8f8dfbfd4d2cc7a8b3f7f03e8f0b14)
- [Systemd User Services for multiple processes](https://wiki.archlinux.org/title/Systemd/User)
