#include <Arduino.h>
#include <DHT.h>
#include <ArduinoJson.h>

#define DHT_PIN        4
#define DHT_TYPE       DHT22
#define READ_DELAY_MS  2500   // 2s mínimo del datasheet + margen
#define RETRY_COUNT    3      // reintentos antes de emitir error
#define RETRY_DELAY_MS 200    // espera entre reintentos

DHT dht(DHT_PIN, DHT_TYPE);

struct Reading {
    float temperature;
    float humidity;
    bool ok;
};

Reading readSensor() {
    for (int i = 0; i < RETRY_COUNT; i++) {
        float h = dht.readHumidity();
        float t = dht.readTemperature();
        if (!isnan(h) && !isnan(t)) {
            return {t, h, true};
        }
        if (i < RETRY_COUNT - 1) delay(RETRY_DELAY_MS);
    }
    return {0, 0, false};
}

void setup() {
    Serial.begin(115200);
    dht.begin();
    // El DHT22 necesita ~1s para estabilizarse tras el encendido.
    delay(2000);
}

void loop() {
    delay(READ_DELAY_MS);

    Reading r = readSensor();

    JsonDocument doc;
    if (!r.ok) {
        doc["error"] = "DHT22 read failed";
    } else {
        doc["temperature_c"] = round(r.temperature * 100.0) / 100.0;
        doc["humidity_pct"]  = round(r.humidity    * 100.0) / 100.0;
        doc["timestamp_ms"]  = millis();
    }

    serializeJson(doc, Serial);
    Serial.println();
}
