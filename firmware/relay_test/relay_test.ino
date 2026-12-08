// Minimal relay test - nothing but "pulse one relay pin", to tell a firmware fault
// from an electrical one. No sensors, no EEPROM, no watchdog, no control logic.
//
// Send "P<pin>,<ms>" (e.g. "P2,100") -> prints "ON <pin>", holds the pin LOW for ms (50-500,
// default 500 if omitted), prints "OFF <pin>".
// Prints "ALIVE <millis>" every second so a freeze is obvious.
// Relays are active-LOW.

const int PINS[] = {2, 3, 4, 5, 6, 7};

void setup() {
  for (int k = 0; k < 6; k++) { digitalWrite(PINS[k], HIGH); pinMode(PINS[k], OUTPUT); }
  Serial.begin(9600);
  Serial.println("RELAY_TEST READY");
}

unsigned long lastAlive = 0;

void loop() {
  if (Serial.available()) {
    char c = Serial.read();
    if (c == 'P') {
      int pin = Serial.parseInt();
      long ms = 500;
      if (Serial.peek() == ',') { Serial.read(); ms = Serial.parseInt(); }
      if (ms < 50) ms = 50;
      if (ms > 500) ms = 500;
      if (pin >= 2 && pin <= 7) {
        Serial.print("ON "); Serial.println(pin);
        digitalWrite(pin, LOW);
        delay(ms);
        digitalWrite(pin, HIGH);
        Serial.print("OFF "); Serial.println(pin);
      }
    }
  }
  if (millis() - lastAlive >= 1000) {
    lastAlive = millis();
    Serial.print("ALIVE "); Serial.println(lastAlive);
  }
}
