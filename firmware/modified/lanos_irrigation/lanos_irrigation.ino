// L.A.N.O.S. irrigation controller
// Pulse-and-soak: when moisture drops below startBelow, give a pulseMs pulse (set from the
// dashboard with SETPULSE,<ms>; saved in EEPROM), wait
// SOAK_MS for the water to reach the sensor, re-check, repeat until within stopMargin
// of stopAt. Measures every 2 s, logs CSV over serial. (The pumps are high-flow - a
// continuous run until the sensor responds would flood the cup before it ever reacts.)
//
// Calibration lives in EEPROM and is set from the dashboard over serial,
// so recalibrating never needs a re-upload. Serial commands (one per line):
//   CAL,<cup>,<dry>,<wet>   save calibration for that cup (also arms it)
//   ARM,<cup>,<1|0>         allow / forbid automatic watering for that cup
//   PAUSE,<cup>,<1|0>       hold that cup's pump off (auto-resumes after 10 min)
//   HOLDALL,<1|0>           pause / resume watering for every cup (saved, no time limit)
//   RUN,<cup>,<ms>          run that pump now for ms (max MAX_MANUAL_MS; 0 = stop). Works in every
//                           state (paused, monitor-only, calibrating) and nothing but its own
//                           timer or RUN,<cup>,0 ends it - it's an explicit request from a person.
//   SETPULSE,<ms>           automatic pulse length, all cups (saved)
//   DAY,<yyyymmdd>          today's date from the PC; a new date resets the daily limit
//   GETCAL                  re-print calibration: #CAL,<cup>,<dry>,<wet>,<armed>
//                           and #HOLD, #PULSE, #DAY, #USED,<cup>,<ms today>
//                           and hold state:       #HOLD,<1|0>
// Cups outside this board's range are ignored, so the PC can send to both boards.
//
// A cup is monitor-only until it is calibrated (or armed from the dashboard):
// an unplugged sensor pin floats and reads garbage, which must never run a pump.

#ifndef BOARD_ID
#define BOARD_ID 1
#endif
#include <EEPROM.h>
#include <avr/wdt.h>
// Watchdog: if the board ever hangs (it did on 10/6, mid pump run, after motor noise),
// it resets itself within 2 s - and a reset always switches every relay off.

const int BOARD = BOARD_ID;   // set to 2 on the second Arduino (cups 7-12)
const int NUM = 6;
// Relay pin for each cup, in cup order. Board 2's relay wiring is offset by two
// (found 9/29 by pressing each cup's Water button and watching which relay lit).
#if BOARD_ID == 2
const int relayPins[NUM]  = {6, 7, 2, 3, 4, 5};   // cups 7-12
#else
const int relayPins[NUM]  = {2, 3, 4, 5, 6, 7};   // cups 1-6
#endif
const int sensorPins[NUM] = {A0, A1, A2, A3, A4, A5};

// Per-sensor calibration (raw ADC readings). These are only the defaults -
// values saved from the dashboard (EEPROM) override them at boot.
float dryValue[NUM] = {591, 591, 591, 591, 591, 591};  // in air   = 0%
float wetValue[NUM] = {366, 366, 366, 366, 366, 366};  // in water = 100%

// Watering band (moisture %)
float startBelow = 40.0;  // pump ON when moisture falls below this
float stopAt     = 60.0;  // target moisture
float stopMargin = 3.0;   // stop the cycle this close to target

const unsigned long SAMPLE_MS     = 2000;   // log every 2 seconds
const unsigned long MIN_ON_MS     = 200;    // shortest pump run, manual or automatic. 11/14: at 0.1 s
                                            // some pumps didn't push any water (motor never spun up)
const unsigned int  PULSE_DEFAULT = 200;    // automatic pulse length until set from the dashboard
                                            // (SETPULSE, saved in EEPROM). 0.5 s was too much water,
                                            // 0.05 s may not let the motor spin up - tune on the bench.
const unsigned long SOAK_MS       = 30000;  // automatic: wait after each pulse before re-checking
const byte          MAX_PULSES    = 30;     // automatic: give up after this many pulses in one cycle
                                            // (30 x 100 ms = 3 s of pumping max per cycle)
                                            // ...then SAFETY_CUTOFF switches the cup to monitor-only
                                            // (it used to retry after 10 min - on 10/15 a cup whose
                                            // tube fed a different pot pulsed all day that way)
const unsigned long MAX_MANUAL_MS = 500;    // longest manual run
const unsigned int  DAILY_MS      = 5000;   // DAILY LIMIT per cup: at most 5 s of pumping per day
                                            // (Chris, 10/15: water everywhere). Manual runs count
                                            // toward it; automatic watering stops when it's used up.
                                            // The day comes from the PC (DAY command); kept in EEPROM
                                            // so a reboot never resets it.
const unsigned long MAX_ON_MS     = 500;    // HARD LIMIT: no pump is ever on longer than this,
                                            // whatever asked for it (Chris, 10/6: high-flow pumps)
const unsigned long PAUSE_MS      = 600000; // calibration pause auto-expires after 10 min

// Sensor fault: a powered sensor reads ~250 (water) to ~625 (air). Outside this band the
// wire is loose / unpowered (reads ~0) or the pin is floating (reads anything, often 700-900).
// A faulted cup never waters automatically (manual runs still work). Clears after FAULT_CLEAR
// good readings in a row so one stray value can't flap it.
const float FAULT_LOW   = 150;
const float FAULT_HIGH  = 680;
const byte  FAULT_CLEAR = 3;
// Spike filter: a cup only counts as dry after DRY_CONFIRM full readings (2 s apart) in a row
// below startBelow. A single glitch reading (11/14: cup 2's sensor jumped from ~340 to 440-620
// raw about once a minute, i.e. "0%") then never starts a watering cycle.
const byte  DRY_CONFIRM = 3;

const unsigned long EE_MAGIC_V1 = 0x4C414E31;  // "LAN1": calibration only
const unsigned long EE_MAGIC    = 0x4C414E32;  // "LAN2": calibration + armed flags
const int EE_ARMED = 4 + NUM * 8;              // one byte per cup after the floats
const int EE_HOLD  = EE_ARMED + NUM;           // one byte: all watering paused
const int EE_PULSE = EE_HOLD + 1;              // uint16: automatic pulse length, ms
const int EE_DAY   = EE_PULSE + 2;             // uint32: day the usage below belongs to (yyyymmdd)
const int EE_USED  = EE_DAY + 4;               // uint16 per cup: ms pumped that day

bool holdAll = false;
unsigned int pulseMs = PULSE_DEFAULT;
unsigned long today = 0;             // yyyymmdd from the PC; 0 = unknown -> no automatic watering
unsigned int usedMs[NUM] = {0};      // pumping today, ms
bool limitLogged[NUM] = {false};     // DAILY_LIMIT already logged today
volatile unsigned long runMs[NUM] = {0};       // length of the run the ISR just ended
bool armed[NUM]  = {false};
// Pump state shared with the 1 ms timer interrupt that switches pumps off (see ISR below).
volatile bool pumpOn[NUM] = {false};
volatile unsigned long pumpLimit[NUM] = {0};   // how long this run may last, ms
volatile bool offPending[NUM] = {false};       // ISR switched it off; main loop still has to log it
bool paused[NUM] = {false};
bool fault[NUM]  = {false};          // sensor reading implausible
byte goodRun[NUM] = {0};             // consecutive plausible readings while faulted
byte dryRun[NUM]  = {0};             // consecutive full readings below startBelow
byte lowRun[NUM]  = {0};             // consecutive full readings below the stop target
bool manual[NUM] = {false};          // pump running because of a RUN command
unsigned long manualMs[NUM] = {0};
bool cycling[NUM] = {false};         // in an automatic pulse-and-soak cycle
byte pulses[NUM]  = {0};             // pulses given in the current cycle
unsigned long nextPulse[NUM] = {0};  // earliest time for the next pulse (end of soak)
float lastRaw[NUM] = {0}, lastPct[NUM] = {0};  // latest reading, for log rows between reads
volatile unsigned long pumpStart[NUM] = {0};
unsigned long pausedAt[NUM] = {0};
unsigned long lastSample = 0;

// Every line sent to the PC ends in *HH, the XOR of all its characters in hex (as in NMEA).
// The PC drops any line whose checksum doesn't match: board 2's USB link was losing
// characters every few minutes on 10/6 ("1146.1" arriving as "146.1").
class CheckedOut : public Print {
 public:
  uint8_t ck = 0;
  size_t write(uint8_t c) { ck ^= c; return Serial.write(c); }
  void end() {
    Serial.write('*');
    const char hex[] = "0123456789ABCDEF";
    Serial.write(hex[ck >> 4]); Serial.write(hex[ck & 15]);
    Serial.println();
    ck = 0;
  }
};
CheckedOut out;

char cmdBuf[40];
byte cmdLen = 0;

void loadCal() {
  unsigned long magic;
  EEPROM.get(0, magic);
  if (magic != EE_MAGIC && magic != EE_MAGIC_V1) return;
  for (int i = 0; i < NUM; i++) {
    float d, w;
    EEPROM.get(4 + i * 8, d);
    EEPROM.get(8 + i * 8, w);
    if (d > w + 20 && d <= 1023 && w >= 0) { dryValue[i] = d; wetValue[i] = w; }
    if (magic == EE_MAGIC) armed[i] = EEPROM.read(EE_ARMED + i) == 1;
  }
  if (magic == EE_MAGIC) {
    holdAll = EEPROM.read(EE_HOLD) == 1;
    unsigned int p;
    EEPROM.get(EE_PULSE, p);             // erased EEPROM reads 0xFFFF -> keep the default
    if (p >= MIN_ON_MS && p <= MAX_ON_MS) pulseMs = p;
    unsigned long d;
    EEPROM.get(EE_DAY, d);
    if (d >= 20260101UL && d <= 21001231UL) {   // erased EEPROM = 0xFFFFFFFF -> day unknown
      today = d;
      for (int i = 0; i < NUM; i++) {
        unsigned int u;
        EEPROM.get(EE_USED + i * 2, u);
        usedMs[i] = (u == 0xFFFF) ? DAILY_MS : u;   // unreadable -> assume used up (fail dry)
      }
    }
  }
}

void printUsed(int i) {
  out.print("#USED,"); out.print((BOARD - 1) * NUM + i + 1); out.print(',');
  out.print(usedMs[i]); out.end();
}

void printDay() {
  out.print("#DAY,"); out.print(today); out.end();
}

// Count pumping toward today's limit (called from the main loop, never the ISR).
void addUsage(int i, unsigned long ms) {
  unsigned long u = (unsigned long)usedMs[i] + ms;
  usedMs[i] = u > 65000UL ? 65000 : u;
  EEPROM.put(EE_USED + i * 2, usedMs[i]);
  printUsed(i);
}

void saveCal() {
  EEPROM.put(0, EE_MAGIC);
  for (int i = 0; i < NUM; i++) {
    EEPROM.put(4 + i * 8, dryValue[i]);
    EEPROM.put(8 + i * 8, wetValue[i]);
    EEPROM.update(EE_ARMED + i, armed[i] ? 1 : 0);
  }
  EEPROM.update(EE_HOLD, holdAll ? 1 : 0);
  EEPROM.put(EE_PULSE, pulseMs);
}

void printHold() {
  out.print("#HOLD,"); out.print(holdAll ? 1 : 0); out.end();
  out.print("#PULSE,"); out.print(pulseMs); out.end();
}

void printCal(int i) {
  out.print("#CAL,"); out.print((BOARD - 1) * NUM + i + 1); out.print(',');
  out.print(dryValue[i], 1); out.print(',');
  out.print(wetValue[i], 1); out.print(',');
  out.print(armed[i] ? 1 : 0); out.end();
}

void setup() {
  MCUSR = 0;
  wdt_disable();                       // in case we got here from a watchdog reset
  Serial.begin(9600);
  for (int i = 0; i < NUM; i++) {
    digitalWrite(relayPins[i], HIGH);  // relays are active-LOW: set OFF *before* making it an
    pinMode(relayPins[i], OUTPUT);     // output, so no relay blips on at boot
    pinMode(sensorPins[i], INPUT);
  }
  loadCal();
  delay(500);
  out.print("time_s,cup,raw,moisture_pct,pump,event"); out.end();
  for (int i = 0; i < NUM; i++) printCal(i);
  printHold();
  printDay();
  for (int i = 0; i < NUM; i++) printUsed(i);
  OCR0A = 0x80;                        // fire TIMER0_COMPA mid-way through each ~1 ms tick
  TIMSK0 |= _BV(OCIE0A);
  wdt_enable(WDTO_2S);
}

void servicePumps();

float readPercent(int i, float &raw) {
  long sum = 0;
  for (int k = 0; k < 10; k++) {
    sum += analogRead(sensorPins[i]);
    servicePumps();                    // keep pulses accurate while sensors are being read
    delay(10);
  }
  raw = sum / 10.0;
  float pct = (dryValue[i] - raw) / (dryValue[i] - wetValue[i]) * 100.0;
  return constrain(pct, 0.0, 100.0);
}

void setPump(int i, bool on) {
  unsigned long lim = manual[i] ? manualMs[i] : pulseMs;
  if (lim > MAX_ON_MS) lim = MAX_ON_MS;
  if (lim < MIN_ON_MS) lim = MIN_ON_MS;
  uint8_t sreg = SREG;
  cli();                               // the timer ISR reads these - update them together
  bool wasOn = pumpOn[i];
  unsigned long ran = millis() - pumpStart[i];
  digitalWrite(relayPins[i], on ? LOW : HIGH);
  pumpOn[i] = on;
  offPending[i] = false;
  if (on) { pumpStart[i] = millis(); pumpLimit[i] = lim; }
  SREG = sreg;
  if (wasOn && !on) addUsage(i, ran);  // stopped early (pause, Stop button...) - still counts
}

// Runs every ~1 ms (Timer0 compare match - Timer0 already ticks for millis(); this adds
// a second interrupt on it without disturbing millis). Switches pumps off exactly on time
// even while the main loop is busy - e.g. blocked sending a batch of readings over USB,
// which at 9600 baud can take ~150 ms and would otherwise stretch a 50 ms pulse 4x.
// Also means the MAX_ON_MS cap holds even if the main loop gets stuck.
ISR(TIMER0_COMPA_vect) {
  unsigned long now = millis();
  for (int i = 0; i < NUM; i++) {
    if (pumpOn[i] && now - pumpStart[i] >= pumpLimit[i]) {
      digitalWrite(relayPins[i], HIGH);
      pumpOn[i] = false;
      runMs[i] = now - pumpStart[i];
      offPending[i] = true;
    }
  }
}

void logRow(int i, float raw, float pct, const char* event) {
  out.print(millis() / 1000.0, 1); out.print(',');
  out.print((BOARD - 1) * NUM + i + 1); out.print(',');
  out.print(raw, 1); out.print(',');
  out.print(pct, 1); out.print(',');
  out.print(pumpOn[i] ? 1 : 0); out.print(',');
  out.print(event); out.end();
}

// Logs runs the timer ISR has ended (the ISR does the switching; it can't print).
void servicePumps() {
  unsigned long now = millis();
  for (int i = 0; i < NUM; i++) {
    if (!offPending[i]) continue;
    offPending[i] = false;
    addUsage(i, runMs[i]);
    if (manual[i]) {
      manual[i] = false;
      logRow(i, lastRaw[i], lastPct[i], "MANUAL_OFF");
    } else {
      nextPulse[i] = now + SOAK_MS;
      logRow(i, lastRaw[i], lastPct[i], "PUMP_OFF");
    }
  }
}

// Automatic watering is stopped (pump off, cycle abandoned) - used by pause/hold/etc.
void stopAuto(int i, const char* &event) {
  if (pumpOn[i] && !manual[i]) { setPump(i, false); event = "PUMP_OFF"; }
  cycling[i] = false;
}

void control(int i, bool logAlways) {
  float raw;
  float pct = readPercent(i, raw);
  lastRaw[i] = raw; lastPct[i] = pct;
  unsigned long now = millis();
  const char* event = "";

  // fault state gets its own log row so it never hides a pump event
  bool justCleared = false;
  if (raw < FAULT_LOW || raw > FAULT_HIGH) {
    goodRun[i] = 0;
    if (!fault[i]) { fault[i] = true; logRow(i, raw, pct, "SENSOR_FAULT"); }
  } else if (fault[i] && ++goodRun[i] >= FAULT_CLEAR) {
    fault[i] = false;
    justCleared = true;              // wait one more cycle before trusting it for watering
    logRow(i, raw, pct, "SENSOR_OK");
  }

  // spike filter counters (control() runs once per 2 s sample for every cup)
  dryRun[i] = (pct < startBelow) ? (dryRun[i] < 255 ? dryRun[i] + 1 : 255) : 0;
  lowRun[i] = (pct < stopAt - stopMargin) ? (lowRun[i] < 255 ? lowRun[i] + 1 : 255) : 0;

  if (manual[i]) {
    // manual run in progress - servicePumps() ends it; nothing else touches it
  } else if (holdAll) {
    stopAuto(i, event);                // everything paused from the dashboard
  } else if (paused[i]) {
    stopAuto(i, event);
    if (now - pausedAt[i] >= PAUSE_MS) {
      paused[i] = false;
      event = "RESUMED";
    }
  } else if (!armed[i]) {
    stopAuto(i, event);                // monitor-only: never water
  } else if (fault[i] || justCleared) {
    stopAuto(i, event);                // reading can't be trusted
  } else if (pumpOn[i]) {
    // pulse in progress - servicePumps() ends it on time
  } else if (today == 0) {
    cycling[i] = false;                // PC hasn't told us the date - can't track the daily limit
  } else if (cycling[i]) {
    if (pct >= stopAt - stopMargin) {
      cycling[i] = false;
      event = "CYCLE_DONE";
    } else if ((long)(now - nextPulse[i]) >= 0 && lowRun[i] >= DRY_CONFIRM) {
      // soak finished and still below target for DRY_CONFIRM readings in a row
      if (pulses[i] >= MAX_PULSES) {
        // water isn't reaching this sensor (wrong tube? empty reservoir? sensor out of the
        // soil?) - stop for good and wait for a person: switch the cup to monitor-only
        cycling[i] = false;
        armed[i] = false;
        saveCal();
        printCal(i);
        event = "SAFETY_CUTOFF";
      } else if (usedMs[i] + pulseMs > DAILY_MS) {
        cycling[i] = false;
        if (!limitLogged[i]) { limitLogged[i] = true; event = "DAILY_LIMIT"; }
      } else {
        pulses[i]++;
        setPump(i, true);
        event = "PUMP_ON";
      }
    }
  } else if (dryRun[i] >= DRY_CONFIRM) {   // dry for DRY_CONFIRM readings in a row, not a spike
    if (usedMs[i] + pulseMs > DAILY_MS) {
      if (!limitLogged[i]) { limitLogged[i] = true; event = "DAILY_LIMIT"; }
    } else {
      cycling[i] = true;               // start a cycle with the first pulse
      pulses[i] = 1;
      setPump(i, true);
      event = "PUMP_ON";
    }
  }

  if (logAlways || event[0] != '\0') logRow(i, raw, pct, event);
}

// Returns local index 0-5 for a global cup number, or -1 if not on this board.
int localCup(int cup) {
  int i = cup - (BOARD - 1) * NUM - 1;
  return (i >= 0 && i < NUM) ? i : -1;
}

void handleCommand(char* cmd) {
  if (strcmp(cmd, "GETCAL") == 0) {
    for (int i = 0; i < NUM; i++) printCal(i);
    printHold();
    printDay();
    for (int i = 0; i < NUM; i++) printUsed(i);
    return;
  }
  if (strncmp(cmd, "DAY,", 4) == 0) {
    // The PC's date. A new day starts each cup's 5 s allowance over; the same day again
    // (reconnect, app restart) changes nothing. Saved, so a reboot keeps today's usage.
    unsigned long d = strtoul(cmd + 4, NULL, 10);
    if (d >= 20260101UL && d <= 21001231UL && d != today) {
      today = d;
      EEPROM.put(EE_DAY, today);
      for (int i = 0; i < NUM; i++) {
        usedMs[i] = 0;
        limitLogged[i] = false;
        EEPROM.put(EE_USED + i * 2, usedMs[i]);
      }
    }
    printDay();
    for (int i = 0; i < NUM; i++) printUsed(i);
    return;
  }
  if (strncmp(cmd, "SETPULSE,", 9) == 0) {
    unsigned long p = strtoul(cmd + 9, NULL, 10);
    if (p < MIN_ON_MS) p = MIN_ON_MS;
    if (p > MAX_ON_MS) p = MAX_ON_MS;
    pulseMs = p;
    saveCal();
    printHold();                       // reports #HOLD and #PULSE
    return;
  }
  if (strncmp(cmd, "HOLDALL,", 8) == 0) {
    bool on = atoi(cmd + 8) != 0;
    if (on != holdAll) {
      holdAll = on;
      saveCal();
      for (int i = 0; i < NUM; i++) {
        if (on && !manual[i]) setPump(i, false);   // manual runs are never interrupted
        float raw;
        float pct = readPercent(i, raw);
        logRow(i, raw, pct, on ? "HOLD_ON" : "HOLD_OFF");
      }
    }
    printHold();
    return;
  }
  char* name = strtok(cmd, ",");
  char* a = strtok(NULL, ",");
  char* b = strtok(NULL, ",");
  char* c = strtok(NULL, ",");
  if (!name || !a || !b) return;
  int i = localCup(atoi(a));
  if (i < 0) return;

  if (strcmp(name, "CAL") == 0 && c) {
    float d = atof(b), w = atof(c);
    if (d > w + 20 && d <= 1023 && w >= 0) {
      dryValue[i] = d; wetValue[i] = w;
      armed[i] = true;
      saveCal();
    }
    printCal(i);
  } else if (strcmp(name, "RUN") == 0) {
    unsigned long ms = strtoul(b, NULL, 10);
    if (ms > MAX_MANUAL_MS) ms = MAX_MANUAL_MS;
    if (ms > 0 && ms < MIN_ON_MS) ms = MIN_ON_MS;
    float raw;
    float pct = readPercent(i, raw);
    if (ms == 0) {
      if (!manual[i]) return;
      setPump(i, false);
      manual[i] = false;
      logRow(i, raw, pct, "MANUAL_OFF");
    } else {
      manual[i] = true;
      manualMs[i] = ms;
      cycling[i] = false;              // a person took over this pump
      lastRaw[i] = raw; lastPct[i] = pct;
      setPump(i, true);                // (re)starts the timer
      logRow(i, raw, pct, "MANUAL_ON");
    }
  } else if (strcmp(name, "ARM") == 0) {
    armed[i] = atoi(b) != 0;
    if (!armed[i] && !manual[i]) setPump(i, false);
    saveCal();
    printCal(i);
    float raw;
    float pct = readPercent(i, raw);
    logRow(i, raw, pct, armed[i] ? "ARMED" : "DISARMED");
  } else if (strcmp(name, "PAUSE") == 0) {
    float raw;
    bool on = atoi(b) != 0;
    if (on) {
      pausedAt[i] = millis();          // repeat PAUSE = keep-alive, restarts the 10 min
      if (paused[i]) return;
      paused[i] = true;
      if (!manual[i]) setPump(i, false);
    } else {
      paused[i] = false;
    }
    float pct = readPercent(i, raw);
    logRow(i, raw, pct, on ? "PAUSED" : "RESUMED");
  }
}

void readCommands() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (cmdLen) { cmdBuf[cmdLen] = '\0'; handleCommand(cmdBuf); cmdLen = 0; }
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = ch;
    }
  }
}

void loop() {
  wdt_reset();                         // a full 6-cup sweep takes ~0.6 s, well under 2 s
  readCommands();
  servicePumps();
  if (millis() - lastSample >= SAMPLE_MS) {
    lastSample = millis();
    for (int i = 0; i < NUM; i++) control(i, true);   // full read + log every 2 s
  }
}
