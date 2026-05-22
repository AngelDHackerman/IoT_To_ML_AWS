"""Validación de lecturas crudas del firmware ESP32.

Filtra payloads que no son JSON válido, que les faltan campos, o cuyas
magnitudes físicas están fuera del rango del DHT22 (datasheet Aosong).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

# Rangos físicos del DHT22 (datasheet Aosong AM2302).
TEMP_C_MIN, TEMP_C_MAX = -40.0, 80.0
HUMIDITY_PCT_MIN, HUMIDITY_PCT_MAX = 0.0, 100.0

REQUIRED_FIELDS = ("temperature_c", "humidity_pct", "timestamp_ms")


@dataclass
class ValidationResult:
    ok: bool
    record: dict | None
    reason: str | None


def validate_line(raw: str) -> ValidationResult:
    raw = raw.strip()
    if not raw:
        return ValidationResult(False, None, "empty_line")

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return ValidationResult(False, None, f"json_decode_error:{exc.msg}")

    if not isinstance(payload, dict):
        return ValidationResult(False, None, "not_an_object")

    # El firmware emite {"error": "..."} cuando la lectura del sensor falla.
    if "error" in payload:
        return ValidationResult(False, None, f"firmware_error:{payload['error']}")

    missing = [f for f in REQUIRED_FIELDS if f not in payload]
    if missing:
        return ValidationResult(False, None, f"missing_fields:{','.join(missing)}")

    t = payload["temperature_c"]
    h = payload["humidity_pct"]
    ts = payload["timestamp_ms"]

    if not isinstance(t, (int, float)) or not isinstance(h, (int, float)):
        return ValidationResult(False, None, "non_numeric_measurement")
    if not isinstance(ts, int):
        return ValidationResult(False, None, "non_integer_timestamp")

    if not TEMP_C_MIN <= t <= TEMP_C_MAX:
        return ValidationResult(False, None, f"temp_out_of_range:{t}")
    if not HUMIDITY_PCT_MIN <= h <= HUMIDITY_PCT_MAX:
        return ValidationResult(False, None, f"humidity_out_of_range:{h}")

    return ValidationResult(True, payload, None)
