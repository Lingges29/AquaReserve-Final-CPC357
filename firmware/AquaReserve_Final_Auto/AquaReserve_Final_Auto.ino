/*
  AquaReserve - CPC357
  Integrated Hardware and Cloud Firmware
  Board: Cytron Maker Feather AIoT S3
  Reviewed from the original 1134-line sketch, 25 December 2026
  Calibrated automatic firmware - equal-priority pump scheduling.
  Both pumps may operate concurrently when their independent demands
  are active and all existing safety conditions permit operation.
  Fixed pump runtime cutoffs disabled by request; supervised use only.
  Sensor-based stops and restart delays remain active.
  Supervised prototype; MQTT TLS telemetry enabled.
*/

// =========================================
// 1. SYSTEM CONFIGURATION
// =========================================

#include <Arduino.h>
#include <esp_arduino_version.h>
#include <math.h>
#include <string.h>

#define ENABLE_MQTT 1

#if ENABLE_MQTT
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <time.h>
#include "root_ca.h"
#include "secrets.h"
#endif

const bool ENABLE_AUTO = true;

// Float 1 safety approval
const bool F1_FAILSAFE_VERIFIED = false;
// F1 wire-break behavior is not fail-safe: supervised prototype only.
const bool ALLOW_SUPERVISED_TEST = true;

// =========================================
// 2. GPIO ASSIGNMENTS
// =========================================

const int FLOAT_1 = 6;
const int FLOAT_2 = 5;
const int FLOAT_3 = 4;

const int RAIN_PIN = 10;
const int SOIL_PIN = 9;

const int TRIG_PIN = 38;
const int ECHO_PIN = 39;

const int SERVO_PIN = 21;
const int SERVO_CHANNEL = 0;

const int RELAY_1 = 17;
const int RELAY_2 = 18;

const int RELAY_ON = HIGH;
const int RELAY_OFF = LOW;

// Current observed float orientations
const int F1_SAFE_LEVEL = HIGH;
const int F2_FULL_LEVEL = HIGH;
const int F3_FULL_LEVEL = HIGH;

// =========================================
// 3. SENSOR CALIBRATION
// =========================================

// Rain sensor calibration (unchanged)
const int RAIN_DRY_RAW = 4095;
const int RAIN_WET_RAW = 2250;

// Soil moisture calibration
const int SOIL_DRY_RAW = 4090;
const int SOIL_WET_RAW = 2200;

// Irrigation thresholds (unchanged)
const float SOIL_START = 30.0;
const float SOIL_STOP = 60.0;

// Roof tank ultrasonic calibration
const float EMPTY_DISTANCE = 16.04;
const float FULL_DISTANCE = 2.50;

const bool ULTRASONIC_VERIFIED = true;

// =========================================
// 4. SERVO AND TIMING SETTINGS
// =========================================

const int SERVO_CLOSED_US = 1000;
const int SERVO_OPEN_US = 2000;

const unsigned long FLOAT_DEBOUNCE_MS = 300;
const unsigned long PUMP_RESTART_MS = 3000;

const unsigned long ANALOG_INTERVAL = 200;
const unsigned long ULTRASONIC_INTERVAL = 1000;
const unsigned long SERIAL_INTERVAL = 1000;
const unsigned long MQTT_INTERVAL = 5000;

// Pump operation is demand-driven, without fixed runtime cutoffs.
// Accumulated commanded runtime remains visible for supervised monitoring.
// Stop the prototype locally if a sensor or actuator fails to respond.

// =========================================
// 5. SYSTEM VARIABLES
// =========================================
bool armed = false;
bool servoReady = false;
bool lidOpen = false;

bool servoFault = false;
const char* faultReason = "";
bool irrigationDemand = false;
bool rainState = false;

// Independent commanded relay states: neither pump has scheduling priority.
// Actual motor movement is not measured by the ESP32.
bool pump1On = false;
bool pump2On = false;

int rainRaw = -1;
int soilRaw = -1;

float soilPercent = NAN;
float distanceCM = NAN;
float roofPercent = NAN;

bool ultrasonicValid = false;

int rainDetected = -1;
int supplySafe = -1;
int supplyFull = -1;
int roofFull = -1;
int refillRequired = -1;
int irrigationRequired = -1;

bool lowWaterProtection = true;

const char* supplyState = "FAULT";
const char* soilCondition = "UNKNOWN";
const char* safetyReason = "System disarmed";

// Accumulated commanded ON time, retained across safety pauses and disarming.
unsigned long pump1RunMs = 0;
unsigned long pump2RunMs = 0;
unsigned long lastAccounted = 0;
// Each pump has its own OFF timestamp and restart delay.
unsigned long lastPump1Off = 0;
unsigned long lastPump2Off = 0;
bool pump1Waiting = false;
bool pump2Waiting = false;

unsigned long lastAnalog = 0;
unsigned long lastUltrasonic = 0;
unsigned long lastSerial = 0;
bool analogReady = false;
bool analogSampled = false;
bool ultrasonicSampled = false;

// =========================================
// 6. FLOAT SWITCH DEBOUNCING
// =========================================

struct FloatInput {
  int candidate = -1;
  int stable = -1;
  unsigned long changedAt = 0;
  unsigned long uncertainSince = 0;

  int update(int raw, unsigned long now) {
    if (raw != candidate) {
      candidate = raw;
      if (stable >= 0) uncertainSince = now;
      stable = -1;
      changedAt = now;
    }

    if (now - changedAt >= FLOAT_DEBOUNCE_MS) {
      stable = candidate;
    }

    return stable;
  }
};

FloatInput float1;
FloatInput float2;
FloatInput float3;

// =========================================
// 7. HELPER FUNCTIONS
// =========================================

const char* yesNo(int value) {
  if (value == 1) return "YES";
  if (value == 0) return "NO";
  return "UNKNOWN";
}

int normalizeFloat(int reading, int activeLevel) {
  if (reading < 0) return -1;
  return reading == activeLevel ? 1 : 0;
}

bool calibrationValid(int dry, int wet) {
  return dry >= 0 && dry <= 4095 &&
         wet >= 0 && wet <= 4095 &&
         abs(dry - wet) >= 30;
}

int readAnalogAverage(int pin) {
  long total = 0;

  for (int i = 0; i < 8; i++) {
    total += analogRead(pin);
  }

  return total / 8;
}

// =========================================
// 8. SERVO CONTROL
// =========================================

bool writeServo(int pulseWidth) {
  if (!servoReady) return false;
  uint32_t duty = (uint32_t)(pulseWidth * 16384.0 / 20000.0);
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  return ledcWrite(SERVO_PIN, duty);
#else
  ledcWrite(SERVO_CHANNEL, duty);
  return true;
#endif
}
void setupServo() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  servoReady = ledcAttach(SERVO_PIN, 50, 14);
#else
  servoReady = ledcSetup(SERVO_CHANNEL, 50, 14) > 0;
  if (servoReady) ledcAttachPin(SERVO_PIN, SERVO_CHANNEL);
#endif
  if (!writeServo(SERVO_CLOSED_US)) {
    servoFault = true;
    faultReason = "Servo PWM unavailable";
  }
  lidOpen = false;
}
void setLid(bool open) {
  if (open == lidOpen) return;
  if (writeServo(open ? SERVO_OPEN_US : SERVO_CLOSED_US)) {
    lidOpen = open; // commanded output only
  } else {
    servoFault = true;
    faultReason = "Servo PWM command failed";
    armed = false;
  }
}

// =========================================
// 9. PUMP OUTPUT CONTROL
// =========================================

void accountPumpTime(unsigned long now) {

  unsigned long elapsed = now - lastAccounted;
  lastAccounted = now;

  // If both pumps are ON, count elapsed time for both independently.
  // The counters are not cleared by a safety pause.
  if (pump1On) pump1RunMs += elapsed;
  if (pump2On) pump2RunMs += elapsed;
}

// Stop one pump without interrupting the other pump's valid demand.
void stopPump1(unsigned long now) {

  accountPumpTime(now);
  digitalWrite(RELAY_1, RELAY_OFF);

  if (pump1On) {
    lastPump1Off = now;
    pump1On = false;
  }

  pump1Waiting = false;
}

void stopPump2(unsigned long now) {

  accountPumpTime(now);
  digitalWrite(RELAY_2, RELAY_OFF);

  if (pump2On) {
    lastPump2Off = now;
    pump2On = false;
  }

  pump2Waiting = false;
}

// Retain the original global emergency stop behavior.
void stopPumps(unsigned long now) {

  stopPump1(now);
  stopPump2(now);
}

// Drive two independent demands. Switching OFF is performed first;
// each pump may restart only after its own OFF interval has elapsed.
void setPumps(bool requestPump1, bool requestPump2, unsigned long now) {

  accountPumpTime(now);

  if (!requestPump1) stopPump1(now);
  if (!requestPump2) stopPump2(now);

  pump1Waiting = requestPump1 && !pump1On &&
                 now - lastPump1Off < PUMP_RESTART_MS;
  pump2Waiting = requestPump2 && !pump2On &&
                 now - lastPump2Off < PUMP_RESTART_MS;

  if (requestPump1 && !pump1On && !pump1Waiting) {
    digitalWrite(RELAY_1, RELAY_ON);
    pump1On = true;
  }

  if (requestPump2 && !pump2On && !pump2Waiting) {
    digitalWrite(RELAY_2, RELAY_ON);
    pump2On = true;
  }
}

// =========================================
// 10. FLOAT SWITCH READINGS
// =========================================

void readFloatSwitches(unsigned long now) {

  int f1 = float1.update(
    digitalRead(FLOAT_1), now
  );

  int f2 = float2.update(
    digitalRead(FLOAT_2), now
  );

  int f3 = float3.update(
    digitalRead(FLOAT_3), now
  );

  supplySafe = normalizeFloat(f1, F1_SAFE_LEVEL);
  supplyFull = normalizeFloat(f2, F2_FULL_LEVEL);
  roofFull = normalizeFloat(f3, F3_FULL_LEVEL);

  if (supplySafe < 0 || supplyFull < 0) {
    supplyState = "FAULT";
  }

  else if (supplySafe == 0 && supplyFull == 1) {
    supplyState = "FAULT";
  }

  else if (supplySafe == 0) {
    supplyState = "LOW";
  }

  else if (supplyFull == 1) {
    supplyState = "FULL";
  }

  else {
    supplyState = "AVAILABLE";
  }

  lowWaterProtection =
    supplySafe != 1 ||
    strcmp(supplyState, "FAULT") == 0;

  refillRequired =
    roofFull < 0 ? -1 : (roofFull == 0 ? 1 : 0);
}

// =========================================
// 11. RAIN AND SOIL READINGS
// =========================================

void readAnalogSensors() {

  rainRaw = readAnalogAverage(RAIN_PIN);
  soilRaw = readAnalogAverage(SOIL_PIN);

  // Rain sensor calibration

  if (calibrationValid(
        RAIN_DRY_RAW, RAIN_WET_RAW)) {

    float rainRatio =
      (float)(rainRaw - RAIN_DRY_RAW) /
      (RAIN_WET_RAW - RAIN_DRY_RAW);

    // Initial hysteresis relative to slightly wet reference.
    // Verify using actual measurements.

    if (rainRatio >= 0.50) {
      rainState = true;
    }

    else if (rainRatio <= 0.25) {
      rainState = false;
    }

    rainDetected = rainState ? 1 : 0;
  }

  else {
    rainDetected = -1;
  }

  // Soil moisture calibration

  if (calibrationValid(
        SOIL_DRY_RAW, SOIL_WET_RAW)) {

    soilPercent =
      100.0 *
      (soilRaw - SOIL_DRY_RAW) /
      (SOIL_WET_RAW - SOIL_DRY_RAW);

    soilPercent =
      constrain(soilPercent, 0.0f, 100.0f);

    if (soilPercent <= SOIL_START) {
      soilCondition = "DRY";
      irrigationDemand = true;
    }

    else if (soilPercent >= SOIL_STOP) {
      soilCondition = "WET";
      irrigationDemand = false;
    }

    else {
      soilCondition = "NORMAL";
      // Retain previous irrigation decision.
    }

    irrigationRequired =
      irrigationDemand ? 1 : 0;
  }

  else {
    soilPercent = NAN;
    soilCondition = "UNKNOWN";
    irrigationDemand = false;
    irrigationRequired = -1;
  }

  analogReady = true;
}

// =========================================
// 12. ULTRASONIC MONITORING
// =========================================

void readUltrasonic() {

  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);

  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);

  unsigned long duration =
    pulseIn(ECHO_PIN, HIGH, 30000);

  distanceCM = NAN;
  roofPercent = NAN;
  ultrasonicValid = false;

  if (duration == 0) return;

  float distance =
    duration * 0.0343 / 2.0;

  if (distance < 2.0 || distance > 400.0) {
    return;
  }

  distanceCM = distance;

  // Percentage is unavailable until independently verified.

  if (!ULTRASONIC_VERIFIED) return;

  if (distance < FULL_DISTANCE ||
      distance > EMPTY_DISTANCE) {
    return;
  }

  roofPercent =
    100.0 *
    (EMPTY_DISTANCE - distance) /
    (EMPTY_DISTANCE - FULL_DISTANCE);

  ultrasonicValid = true;

  // IMPORTANT:
  // The ultrasonic sensor does not control Pump 1.
}

// =========================================
// 13. AUTOMATIC SYSTEM CONTROL
// =========================================

// Runtime counters are diagnostic only. Reset each counter when its
// corresponding demand is satisfied, or when R is entered.
void updateAutomaticControl(unsigned long now) {
  accountPumpTime(now);

  if (roofFull == 1) {
    if (pump1On) stopPump1(now);
    pump1RunMs = 0;
  }
  if (irrigationRequired == 0) {
    if (pump2On) stopPump2(now);
    pump2RunMs = 0;
  }

  if (servoFault) {
    armed = false;
    stopPumps(now);
    setLid(false);
    safetyReason = faultReason;
    return;
  }
  if (!armed) {
    stopPumps(now);
    setLid(false);
    safetyReason = "System disarmed";
    return;
  }

  const bool supplyValid = strcmp(supplyState, "FAULT") != 0;
  // A normal F1 transition must not cycle an already-open lid.
  // F2 must remain confirmed NOT FULL; never open a closed lid
  // on uncertain F1 data. Pump protection remains unchanged.
  const bool holdOpenDuringF1Transition =
      lidOpen && supplySafe < 0 && supplyFull == 0 &&
      now - float1.uncertainSince <= 1000UL;
  setLid(rainDetected == 1 && supplyFull == 0 &&
         (supplyValid || holdOpenDuringF1Transition));
  if (servoFault) {
    stopPumps(now);
    safetyReason = faultReason;
    return;
  }
  if (lowWaterProtection) {
    stopPumps(now);
    safetyReason = "Insufficient or invalid supply water";
    return;
  }
  if (roofFull < 0) {
    stopPumps(now);
    safetyReason = "Upper tank state unknown";
    return;
  }

  // Equal-priority scheduling:
  // F3 controls roof refill, calibrated soil hysteresis controls irrigation.
  // A full roof tank stops Pump 1 only; satisfied soil stops Pump 2 only.
  // The shared supply/roof-state/fault interlocks above still override both.
  const bool requestPump1 = refillRequired == 1;
  const bool requestPump2 = irrigationRequired == 1;

  setPumps(requestPump1, requestPump2, now);

  if (pump1Waiting || pump2Waiting) {
    safetyReason = "Pump restart delay";
  } else if (irrigationRequired < 0) {
    safetyReason = "Soil reading unavailable";
  } else if (rainDetected < 0) {
    safetyReason = "Rain reading unavailable";
  } else {
    // Concurrent operation is normal, not a safety fault.
    safetyReason = "";
  }
}

// =========================================
// 14. SAFE LOCAL ARMING
// =========================================

bool readyToArm() {
  bool protectionApproved =
      (F1_FAILSAFE_VERIFIED && F1_SAFE_LEVEL == LOW) || ALLOW_SUPERVISED_TEST;
  return ENABLE_AUTO && protectionApproved && servoReady &&
      !servoFault && analogReady &&
      calibrationValid(RAIN_DRY_RAW, RAIN_WET_RAW) &&
      calibrationValid(SOIL_DRY_RAW, SOIL_WET_RAW) &&
      rainDetected >= 0 && irrigationRequired >= 0 && roofFull >= 0 &&
      strcmp(supplyState, "FAULT") != 0;
}
void handleSerialCommands() {
  // Bounded reading prevents serial input from monopolizing the control loop.
  for (int i = 0; i < 32 && Serial.available(); ++i) {
    char c = (char)Serial.read();
    if (c == 'A' || c == 'a') {
      if (!armed && readyToArm()) {
        // Both pumps observe their own 3-second start delay after arming.
        lastPump1Off = lastPump2Off = millis();
        armed = true;
        Serial.println("AUTO armed - supervised operation only");
      } else if (armed) Serial.println("AUTO already armed");
      else Serial.println("AUTO blocked - check sensor state or fault");
    } else if (c == 'S' || c == 's') {
      armed = false;
      stopPumps(millis());
      setLid(false);
      Serial.println("STOP - both pumps OFF");
    } else if (c == 'R' || c == 'r') {
      armed = false;
      stopPumps(millis());
      setLid(false);
      pump1RunMs = pump2RunMs = 0;
      if (!servoFault) faultReason = "";
      Serial.println("Runtime counters reset; inspect hardware before rearming");
    }
  }
}

// =========================================
// 15. SERIAL MONITOR OUTPUT
// =========================================

void printSystemStatus() {

  Serial.println();
  Serial.println("====================================");
  Serial.println("         AQUARESERVE SYSTEM");
  Serial.println("====================================");

  Serial.print("System: ");
  Serial.println(armed ? "AUTO ARMED" : "CALIBRATION / DISARMED");

  Serial.println("------------------------------------");
  Serial.print("Float 1 GPIO: ");
  Serial.println(digitalRead(FLOAT_1));

  Serial.print("Float 2 GPIO: ");
  Serial.println(digitalRead(FLOAT_2));

  Serial.print("Float 3 GPIO: ");
  Serial.println(digitalRead(FLOAT_3));

  Serial.print("Float transition: ");
  Serial.println((supplySafe < 0 || supplyFull < 0 || roofFull < 0)
                 ? "DEBOUNCING / UNKNOWN" : "STABLE");

  Serial.print("Supply Tank: ");
  Serial.println(supplyState);

  Serial.print("Water Sufficient: ");
  Serial.println(yesNo(supplySafe));

  Serial.print("Supply Tank Full: ");
  Serial.println(yesNo(supplyFull));

  Serial.print("Upper Tank Full: ");
  Serial.println(yesNo(roofFull));

  Serial.print("Refill Required: ");
  Serial.println(yesNo(refillRequired));

  Serial.println("------------------------------------");

  Serial.print("Rain Raw: ");
  Serial.println(rainRaw);

  Serial.print("Rain Detected: ");
  Serial.println(yesNo(rainDetected));

  Serial.print("Soil Raw: ");
  Serial.println(soilRaw);

  Serial.print("Soil Moisture (relative demo): ");

  if (isnan(soilPercent)) {
    Serial.println("UNAVAILABLE");
  }

  else {
    Serial.print(soilPercent, 1);
    Serial.println("%");
  }

  Serial.print("Soil Condition: ");
  Serial.println(soilCondition);

  Serial.print("Irrigation Required: ");
  Serial.println(yesNo(irrigationRequired));

  Serial.print("Ultrasonic Distance: ");

  if (isnan(distanceCM)) {
    Serial.println("UNAVAILABLE");
  }

  else {
    Serial.print(distanceCM, 2);
    Serial.println(" cm");
  }

  Serial.print("Upper Tank Estimate: ");

  if (ultrasonicValid) {
    Serial.print(roofPercent, 1);
    Serial.println("%");
  }

  else {
    Serial.println("UNVERIFIED / UNAVAILABLE");
  }

  Serial.println("------------------------------------");

  Serial.print("Lid Command: ");
  Serial.println(lidOpen ? "OPEN" : "CLOSED");

  Serial.print("Pump 1 Command: ");
  Serial.println(pump1On ? "ON" : "OFF");

  Serial.print("Pump 2 Command: ");
  Serial.println(pump2On ? "ON" : "OFF");

  Serial.print("Pump scheduling: ");
  if (pump1On && pump2On) {
    Serial.println("SIMULTANEOUS");
  } else if (pump1On) {
    Serial.println("ROOF REFILL ONLY");
  } else if (pump2On) {
    Serial.println("IRRIGATION ONLY");
  } else {
    Serial.println("BOTH OFF");
  }

  Serial.print("Pump 1 used runtime: ");
  Serial.print(pump1RunMs / 1000.0, 2);
  Serial.println(" s");

  Serial.print("Pump 2 used runtime: ");
  Serial.print(pump2RunMs / 1000.0, 2);
  Serial.println(" s");

  Serial.print("Low Water Protection: ");
  Serial.println(lowWaterProtection ? "ACTIVE" : "INACTIVE");

  Serial.print("Safety Status: ");
  Serial.println(safetyReason);

#if ENABLE_MQTT
  Serial.print("WiFi: ");
  Serial.println(
    WiFi.status() == WL_CONNECTED ?
    "CONNECTED" : "DISCONNECTED"
  );
#else
  Serial.println("Cloud: DISABLED");
#endif

  Serial.println("====================================");
}

// =========================================
// 16. GCP MQTT TELEMETRY
// =========================================

#if ENABLE_MQTT

const char MQTT_HOST[] = "34.143.191.145";
const int MQTT_PORT = 8883;

const char MQTT_USER[] = "aquareserve_device";
const char MQTT_TOPIC[] = "aquareserve/telemetry";

WiFiClientSecure tlsClient;
PubSubClient mqtt(tlsClient);

struct TelemetrySnapshot {
  unsigned long capturedAt;
  int supplySafe;
  int supplyFull;
  int roofFull;
  int refill;
  int irrigation;
  int rain;
  float soil;
  float distance;
  float roof;
  bool ultrasonicValid;
  bool lidOpen;
  bool lowProtection;
  bool pump1On;
  bool pump2On;
  const char* supply;
  const char* soilCondition;
  const char* reason;
};

TelemetrySnapshot snapshot;
bool snapshotReady = false;

portMUX_TYPE snapshotMux =
  portMUX_INITIALIZER_UNLOCKED;

const char* jsonBool(int value) {
  if (value == 1) return "true";
  if (value == 0) return "false";
  return "null";
}

String jsonNumber(float value) {
  if (!isfinite(value)) return "null";
  return String(value, 2);
}

void updateTelemetrySnapshot() {

  portENTER_CRITICAL(&snapshotMux);

  snapshot.capturedAt = millis();
  snapshot.supplySafe = supplySafe;
  snapshot.supplyFull = supplyFull;
  snapshot.roofFull = roofFull;
  snapshot.refill = refillRequired;
  snapshot.irrigation = irrigationRequired;
  snapshot.rain = rainDetected;

  snapshot.soil = soilPercent;
  snapshot.distance = distanceCM;
  snapshot.roof = roofPercent;

  snapshot.ultrasonicValid = ultrasonicValid;
  snapshot.lidOpen = lidOpen;
  snapshot.lowProtection = lowWaterProtection;
  snapshot.pump1On = pump1On;
  snapshot.pump2On = pump2On;

  snapshot.supply = supplyState;
  snapshot.soilCondition = soilCondition;
  snapshot.reason = safetyReason;

  snapshotReady = analogReady;

  portEXIT_CRITICAL(&snapshotMux);
}

void publishTelemetry() {

  TelemetrySnapshot s;
  bool ready;

  portENTER_CRITICAL(&snapshotMux);
  s = snapshot;
  ready = snapshotReady;
  portEXIT_CRITICAL(&snapshotMux);

  if (!ready || millis() - s.capturedAt > 1500) return;

  String soil = jsonNumber(s.soil);
  String distance = jsonNumber(s.distance);
  String roof = jsonNumber(s.roof);

  char payload[1024];

  int length = snprintf(
    payload, sizeof(payload),

    "{"
    "\"device_id\":\"aquareserve-esp32-01\","
    "\"simulated\":false,"
    "\"source\":\"physical_esp32\","
    "\"schema_version\":2,"
    "\"supply_tank_level\":null,"
    "\"supply_water_sufficient\":%s,"
    "\"supply_tank_full\":%s,"
    "\"supply_state\":\"%s\","
    "\"roof_tank_full\":%s,"
    "\"refill_required\":%s,"
    "\"roof_tank_level\":%s,"
    "\"ultrasonic_distance_cm\":%s,"
    "\"ultrasonic_valid\":%s,"
    "\"rain_detected\":%s,"
    "\"soil_moisture\":%s,"
    "\"soil_condition\":\"%s\","
    "\"irrigation_required\":%s,"
    "\"lid_status\":\"%s\","
    "\"pump1_status\":\"%s\","
    "\"pump2_status\":\"%s\","
    "\"operation_mode\":\"AUTO\","
    "\"low_water_protection\":%s,"
    "\"safety_reason\":\"%s\""
    "}",

    jsonBool(s.supplySafe),
    jsonBool(s.supplyFull),
    s.supply,
    jsonBool(s.roofFull),
    jsonBool(s.refill),
    roof.c_str(),
    distance.c_str(),
    s.ultrasonicValid ? "true" : "false",
    jsonBool(s.rain),
    soil.c_str(),
    s.soilCondition,
    jsonBool(s.irrigation),
    s.lidOpen ? "OPEN" : "CLOSED",
    s.pump1On ? "ON" : "OFF",
    s.pump2On ? "ON" : "OFF",
    s.lowProtection ? "true" : "false",
    s.reason
  );

  if (length <= 0 || (size_t)length >= sizeof(payload)) {
    return;
  }

  mqtt.publish(MQTT_TOPIC, payload, false);
}

// Network task runs separately from hardware control.

void networkTask(void* parameter) {

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  tlsClient.setCACert(ROOT_CA);
  tlsClient.setHandshakeTimeout(15);

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1536);
  mqtt.setSocketTimeout(10);

  bool ntpStarted = false;
  unsigned long lastAttempt = 0;
  unsigned long lastPublish = 0;

  char clientID[48];
  uint64_t chipID = ESP.getEfuseMac();

  snprintf(
    clientID, sizeof(clientID),
    "aquareserve-physical-%04lx%08lx",
    (unsigned long)(chipID >> 32),
    (unsigned long)(chipID & 0xffffffffULL)
  );

  for (;;) {

    unsigned long now = millis();

    if (WiFi.status() != WL_CONNECTED) {
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }

    if (!ntpStarted) {
      configTime(0, 0,
        "pool.ntp.org", "time.google.com");
      ntpStarted = true;
    }

    if (time(nullptr) < 1700000000) {
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }

    if (!mqtt.connected()) {

      if (now - lastAttempt >= 5000) {

        lastAttempt = now;

        mqtt.connect(
          clientID,
          MQTT_USER,
          MQTT_PASSWORD
        );
      }
    }

    else {

      mqtt.loop();

      if (now - lastPublish >= MQTT_INTERVAL) {

        lastPublish = now;
        publishTelemetry();
      }
    }

    vTaskDelay(pdMS_TO_TICKS(100));
  }
}

#endif

// =========================================
// 17. SETUP
// =========================================

void setup() {

  Serial.begin(115200);

  digitalWrite(RELAY_1, RELAY_OFF);
  digitalWrite(RELAY_2, RELAY_OFF);
  pinMode(RELAY_1, OUTPUT);
  pinMode(RELAY_2, OUTPUT);

  digitalWrite(RELAY_1, RELAY_OFF);
  digitalWrite(RELAY_2, RELAY_OFF);

  lastAccounted = lastPump1Off = lastPump2Off = millis();

  pinMode(FLOAT_1, INPUT_PULLUP);
  pinMode(FLOAT_2, INPUT_PULLUP);
  pinMode(FLOAT_3, INPUT_PULLUP);

  pinMode(RAIN_PIN, INPUT);
  pinMode(SOIL_PIN, INPUT);

  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);

  digitalWrite(TRIG_PIN, LOW);

  analogReadResolution(12);

  setupServo();

  Serial.println("AquaReserve initialized - DISARMED");
  Serial.println("Supervised prototype only: F1 wire-break limitation");
  Serial.println("A = Arm automatic operation");
  Serial.println("S = Stop system");
  Serial.println("R = Reset runtime counters; remains disarmed");
  Serial.println("Pump scheduling: equal priority, simultaneous demands permitted");
  Serial.println("Fixed runtime cutoffs disabled; supervised operation only");

#if ENABLE_MQTT
  xTaskCreate(
    networkTask,
    "AquaReserveNetwork",
    12288,
    nullptr,
    1,
    nullptr
  );
#endif
}

// =========================================
// 18. MAIN LOOP
// =========================================

void loop() {

  unsigned long now = millis();

  readFloatSwitches(now);

  if (!analogSampled || now - lastAnalog >= ANALOG_INTERVAL) {
    analogSampled = true;
    lastAnalog = now;
    readAnalogSensors();
  }

  handleSerialCommands();

  updateAutomaticControl(millis());

  if (!ultrasonicSampled || now - lastUltrasonic >= ULTRASONIC_INTERVAL) {
    ultrasonicSampled = true;
    lastUltrasonic = now;
    readUltrasonic();
  }

#if ENABLE_MQTT
  updateTelemetrySnapshot();
#endif

  if (millis() - lastSerial >= SERIAL_INTERVAL) {
    lastSerial = millis();
    printSystemStatus();
  }

  delay(20);
}
