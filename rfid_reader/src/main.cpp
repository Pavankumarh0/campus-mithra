/*
 * Campus Mithra - standalone RFID attendance reader.
 *
 * Tap a card on the RC522; the ESP32 posts its UID to the website's
 *   POST /api/attendance/v1/scan   {"cardUid": "A3:2F:91:0C", "ageMs": 0}
 * with this reader's device key, and beeps / blinks the result.
 * The backend decides whose card it is and which session is open on this
 * reader (docs/RFID_BACKEND.md); this board holds no student data.
 *
 * Wiring (ESP32 DevKit V1):
 *   RC522  SDA/SS -> GPIO5    SCK  -> GPIO18   MOSI -> GPIO23
 *          MISO   -> GPIO19   RST  -> GPIO22   IRQ  -> not connected
 *          3.3V   -> 3V3 (never 5V)            GND  -> GND
 *   Status LED  GPIO2 (on-board LED)
 *   Buzzer      GPIO21 -> active buzzer (+), buzzer (-) -> GND  (optional)
 *
 * Taps made while Wi-Fi or the server is down wait in a small queue and are
 * sent later with how long they waited (ageMs), so nobody has to tap twice.
 */

#include <Arduino.h>
#include <SPI.h>
#include <MFRC522.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.h.example to include/secrets.h and fill it in."
#endif

// ---------- pins ----------
#define PIN_RC522_SS   5
#define PIN_RC522_RST  22
#define PIN_LED        2
#define PIN_BUZZER     21

// ---------- tunables ----------
#define SAME_CARD_MS     2000     // the same UID again within this = one tap
#define QUEUE_LEN        16       // taps kept while offline
#define MAX_AGE_MS       600000   // the API refuses older taps (10 min)
#define RETRY_MS         3000     // wait between attempts while offline
#define HTTP_TIMEOUT_MS  8000

MFRC522 rfid(PIN_RC522_SS, PIN_RC522_RST);

struct Tap { char uid[32]; uint32_t at; };
static Tap queue_[QUEUE_LEN];
static int qHead = 0, qCount = 0;

static char lastUid[32] = "";
static uint32_t lastUidAt = 0;
static uint32_t nextTryAt = 0;

// ---------------------------------------------------------------- feedback
static void beep(int times, int onMs, int offMs = 80) {
  for (int i = 0; i < times; i++) {
    digitalWrite(PIN_BUZZER, HIGH);
    digitalWrite(PIN_LED, HIGH);
    delay(onMs);
    digitalWrite(PIN_BUZZER, LOW);
    digitalWrite(PIN_LED, LOW);
    if (i + 1 < times) delay(offMs);
  }
}
static void signalRead()     { beep(1, 40); }          // card seen
static void signalOk()       { beep(1, 250); }         // checked in
static void signalAlready()  { beep(2, 80); }          // already checked in
static void signalRefused()  { beep(3, 150, 100); }    // unknown card, no session, ...
static void signalQueued()   { beep(1, 600); }         // offline, will retry

// ---------------------------------------------------------------- queue
static void enqueue(const char *uid) {
  if (qCount == QUEUE_LEN) {               // full: drop the oldest
    qHead = (qHead + 1) % QUEUE_LEN;
    qCount--;
    Serial.println(F("[rfid] queue full, oldest tap dropped"));
  }
  Tap &t = queue_[(qHead + qCount) % QUEUE_LEN];
  strlcpy(t.uid, uid, sizeof(t.uid));
  t.at = millis();
  qCount++;
}
static void dequeue() { qHead = (qHead + 1) % QUEUE_LEN; qCount--; }

// ---------------------------------------------------------------- wifi
static void wifiBegin() {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[wifi] connecting to %s", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) {
    delay(300);
    Serial.print('.');
  }
  if (WiFi.status() == WL_CONNECTED)
    Serial.printf("\n[wifi] connected, IP %s\n", WiFi.localIP().toString().c_str());
  else
    Serial.println(F("\n[wifi] not connected yet - taps will be queued"));
}

// ---------------------------------------------------------------- api
enum SendResult { SENT, RETRY_LATER };

static SendResult sendTap(const Tap &t) {
  if (WiFi.status() != WL_CONNECTED) return RETRY_LATER;

  uint32_t age = millis() - t.at;
  if (age > MAX_AGE_MS) {
    Serial.printf("[rfid] %s waited too long (%lu ms), dropped\n", t.uid, (unsigned long)age);
    return SENT;                            // drop it
  }

  WiFiClientSecure client;
  if (strlen(CAMPUS_ROOT_CA) > 0) client.setCACert(CAMPUS_ROOT_CA);
  else client.setInsecure();

  HTTPClient http;
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(client, String(CAMPUS_API_URL) + "/api/attendance/v1/scan")) {
    Serial.println(F("[api] bad CAMPUS_API_URL"));
    return RETRY_LATER;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", String("Bearer ") + CAMPUS_READER_KEY);

  JsonDocument req;
  req["cardUid"] = t.uid;
  req["ageMs"] = age;
  String body;
  serializeJson(req, body);

  int code = http.POST(body);
  String resp = code > 0 ? http.getString() : String();
  http.end();

  if (code <= 0) {
    Serial.printf("[api] network error: %s\n", HTTPClient::errorToString(code).c_str());
    return RETRY_LATER;
  }

  JsonDocument doc;
  deserializeJson(doc, resp);
  const char *status  = doc["status"]  | "";
  const char *display = doc["display"] | "";
  Serial.printf("[api] %d %s  %s\n", code, status, display);

  if (code == 201 || strcmp(status, "checked_in") == 0)        { signalOk();      return SENT; }
  if (strcmp(status, "already_checked_in") == 0)               { signalAlready(); return SENT; }
  if (code == 429 || (code >= 500 && code != 503))             { return RETRY_LATER; }
  if (code == 401 || (code == 403 && strlen(status) == 0))
    Serial.println(F("[api] device key rejected - check CAMPUS_READER_KEY / 'attendance' capability"));
  signalRefused();                         // 404 unknown_card, 409 no_open_session, 503 disabled, ...
  return SENT;
}

static void flushQueue() {
  if (qCount == 0 || millis() < nextTryAt) return;
  bool wasQueued = qCount > 1 || millis() - queue_[qHead].at > 1000;
  if (sendTap(queue_[qHead]) == SENT) {
    dequeue();
  } else {
    if (!wasQueued) signalQueued();
    nextTryAt = millis() + RETRY_MS;
  }
}

// ---------------------------------------------------------------- rfid
static bool readCard(char *out, size_t len) {
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) return false;
  size_t n = 0;
  for (byte i = 0; i < rfid.uid.size && n + 3 < len; i++)
    n += snprintf(out + n, len - n, i ? ":%02X" : "%02X", rfid.uid.uidByte[i]);
  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
  return true;
}

// ---------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  digitalWrite(PIN_LED, LOW);
  digitalWrite(PIN_BUZZER, LOW);

  SPI.begin();                               // SCK 18, MISO 19, MOSI 23
  rfid.PCD_Init();
  byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  if (v == 0x00 || v == 0xFF)
    Serial.println(F("[rfid] RC522 not found - check wiring and 3.3V"));
  else
    Serial.printf("[rfid] RC522 ready (version 0x%02X)\n", v);

  wifiBegin();
  if (strlen(CAMPUS_ROOT_CA) == 0)
    Serial.println(F("[api] CAMPUS_ROOT_CA empty: server certificate NOT verified"));
  beep(2, 60);                               // ready
}

void loop() {
  char uid[32];
  if (readCard(uid, sizeof(uid))) {
    uint32_t now = millis();
    if (strcmp(uid, lastUid) == 0 && now - lastUidAt < SAME_CARD_MS) {
      lastUidAt = now;                       // card held on the reader
    } else {
      strlcpy(lastUid, uid, sizeof(lastUid));
      lastUidAt = now;
      // Only the last two bytes in the log, like the dashboard's card hint.
      Serial.printf("[rfid] tap ..%s\n", uid + (strlen(uid) > 5 ? strlen(uid) - 5 : 0));
      signalRead();
      enqueue(uid);
      nextTryAt = 0;                         // try right away
    }
  }
  flushQueue();
  delay(20);
}
