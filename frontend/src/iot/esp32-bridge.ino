// Arduino ESP32 core + ArduinoJson 7. Configure secrets.h before flashing.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_system.h>
#include <esp_timer.h>
#include <time.h>
#include "secrets.h"

const char* origin = "__ORIGIN__";
const char* deviceId = "__DEVICE_ID__";
Preferences state;
String bootId;
uint32_t lastTick;
String nonce() {
  char value[33];
  snprintf(value, sizeof(value), "%08lx%08lx%08lx%08lx",
    (unsigned long)esp_random(), (unsigned long)esp_random(),
    (unsigned long)esp_random(), (unsigned long)esp_random());
  return String(value);
}
uint64_t nowMs() {
  struct timeval t; gettimeofday(&t, nullptr);
  return (uint64_t)t.tv_sec * 1000 + t.tv_usec / 1000;
}
void sample(JsonObject readings) {
  readings["uptime_s"] = esp_timer_get_time() / 1000000.0;
  readings["wifi_rssi_dbm"] = WiFi.RSSI();
  readings["firmware_version"] = "esp32-bridge-3";
  // Add calibrated readings from attached low-voltage sensors here.
}
int sendHttp(const String &path, const String &body, String &response) {
  WiFiClientSecure tls; tls.setCACert(VYLKOR_ROOT_CA);
  HTTPClient http; http.setTimeout(4000);
  if (!http.begin(tls, String(origin) + path)) return -1;
  http.addHeader("X-Vylkor-Device-Key", VYLKOR_DEVICE_KEY);
  http.addHeader("Content-Type", "application/json");
  int code = body.length() ? http.POST(body) : http.GET();
  if (code >= 200 && code < 300) response = http.getString();
  http.end(); return code;
}
bool persist(const JsonDocument &record) {
  String data; serializeJson(record, data);
  return state.putString("pending", data) == data.length();
}
void finishPending(const String &queue, JsonDocument &record) {
  if (record["deviceId"].as<String>() != deviceId) {state.remove("pending"); return;}
  if (record["type"] == "SOFT_RESET" && record["before"].as<String>() == bootId) {
    ESP.restart(); return;  // Device key and Wi-Fi settings remain intact.
  }
  if (!record["ack"].is<JsonObject>()) {
    JsonObject ack = record["ack"].to<JsonObject>();
    ack["executionId"] = record["executionId"].as<String>(); ack["bootId"] = bootId;
    ack["measuredAtMs"] = nowMs(); sample(ack["readings"].to<JsonObject>());
    if (!persist(record)) return;
  }
  String ackBody, reply; serializeJson(record["ack"], ackBody);
  int code = sendHttp(queue + "/" + record["id"].as<String>() + "/ack", ackBody, reply);
  if (code / 100 == 2 || code == 404 || code == 409 || code == 410) state.remove("pending");
}
void setup() {
  WiFi.mode(WIFI_STA); WiFi.setAutoReconnect(true); WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTime(0, 0, "time.google.com", "pool.ntp.org");
  state.begin("vylkor-v3", false); bootId = nonce();
}
void loop() {
  if (WiFi.status() != WL_CONNECTED || time(nullptr) < 1700000000 || millis() - lastTick < 3500) {delay(15); return;}
  lastTick = millis();
  String queue = String("/api/iot/devices/") + deviceId + "/commands";
  String saved = state.getString("pending", "");
  if (saved.length()) {
    JsonDocument record;
    if (!deserializeJson(record, saved)) finishPending(queue, record);
    return; // Retry the exact ACK before measuring or claiming additional work.
  }
  JsonDocument packet; packet["deviceId"] = deviceId; packet["eventId"] = nonce();
  packet["bootId"] = bootId; packet["measuredAtMs"] = nowMs(); sample(packet["readings"].to<JsonObject>());
  String data, reply; serializeJson(packet, data);
  if (sendHttp("/api/iot/telemetry", data, reply) / 100 != 2) return;
  if (sendHttp(queue + "/pending", "", reply) / 100 != 2) return;
  JsonDocument list; if (deserializeJson(list, reply)) return;
  JsonObject cmd = list["commands"][0]; if (cmd.isNull()) return;
  String type = cmd["type"].as<String>();
  if (type != "RUN_DIAGNOSTICS" && type != "SOFT_RESET") return;
  JsonDocument record; record["deviceId"] = deviceId; record["id"] = cmd["id"].as<String>();
  record["type"] = type; record["before"] = bootId; record["executionId"] = nonce();
  if (persist(record)) finishPending(queue, record);
}
