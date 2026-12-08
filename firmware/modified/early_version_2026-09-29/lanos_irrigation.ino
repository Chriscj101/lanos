// L.A.N.O.S. irrigation controller
// Waters when moisture drops below startBelow, runs pump until it gets
// close to stopAt, measures every 2 s, logs CSV over serial.

const int BOARD = 1;   // set to 2 on the second Arduino (cups 7-12)
const int NUM = 6;
const int relayPins[NUM]  = {2, 3, 4, 5, 6, 7};
const int sensorPins[NUM] = {A0, A1, A2, A3, A4, A5};

// Per-sensor calibration (raw ADC readings)
float dryValue[NUM] = {591, 591, 591, 591, 591, 591};  // in air   = 0%
float wetValue[NUM] = {366, 366, 366, 366, 366, 366};  // in water = 100%

// Watering band (moisture %)
float startBelow = 40.0;  // pump ON when moisture falls below this
float stopAt     = 60.0;  // target moisture
float stopMargin = 3.0;   // cut off this close to target (water takes time to reach sensor)

const unsigned long SAMPLE_MS   = 2000;   // log every 2 seconds
const unsigned long MAX_PUMP_MS = 15000;  // safety: longest a pump can run continuously
const unsigned long LOCKOUT_MS  = 60000;  // wait this long after a safety cutoff

bool pumpOn[NUM] = {false};
unsigned long pumpStart[NUM] = {0};
unsigned long lockoutUntil[NUM] = {0};
unsigned long lastSample = 0;

void setup() {
  Serial.begin(9600);
  for (int i = 0; i < NUM; i++) {
    pinMode(relayPins[i], OUTPUT);
    digitalWrite(relayPins[i], HIGH);  // relays are active-LOW, start OFF
    pinMode(sensorPins[i], INPUT);
  }
  delay(500);
  Serial.println("time_s,cup,raw,moisture_pct,pump,event");
}

float readPercent(int i, float &raw) {
  long sum = 0;
  for (int k = 0; k < 10; k++) {
    sum += analogRead(sensorPins[i]);
    delay(10);
  }
  raw = sum / 10.0;
  float pct = (dryValue[i] - raw) / (dryValue[i] - wetValue[i]) * 100.0;
  return constrain(pct, 0.0, 100.0);
}

void setPump(int i, bool on) {
  digitalWrite(relayPins[i], on ? LOW : HIGH);
  pumpOn[i] = on;
  if (on) pumpStart[i] = millis();
}

void logRow(int i, float raw, float pct, const char* event) {
  Serial.print(millis() / 1000.0, 1); Serial.print(',');
  Serial.print((BOARD - 1) * NUM + i + 1); Serial.print(',');
  Serial.print(raw, 1); Serial.print(',');
  Serial.print(pct, 1); Serial.print(',');
  Serial.print(pumpOn[i] ? 1 : 0); Serial.print(',');
  Serial.println(event);
}

void control(int i, bool logAlways) {
  float raw;
  float pct = readPercent(i, raw);
  unsigned long now = millis();
  const char* event = "";

  if (!pumpOn[i]) {
    if (pct < startBelow && now >= lockoutUntil[i]) {
      setPump(i, true);
      event = "PUMP_ON";
    }
  } else {
    if (pct >= stopAt - stopMargin) {
      setPump(i, false);
      event = "PUMP_OFF";
    } else if (now - pumpStart[i] >= MAX_PUMP_MS) {
      setPump(i, false);
      lockoutUntil[i] = now + LOCKOUT_MS;
      event = "SAFETY_CUTOFF";
    }
  }

  if (logAlways || event[0] != '\0') logRow(i, raw, pct, event);
}

void loop() {
  if (millis() - lastSample >= SAMPLE_MS) {
    lastSample = millis();
    for (int i = 0; i < NUM; i++) control(i, true);   // full read + log every 2 s
  } else {
    // while a pump is running, check that cup continuously so it cuts off fast
    for (int i = 0; i < NUM; i++) if (pumpOn[i]) control(i, false);
  }
}
