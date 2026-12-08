# L.A.N.O.S. calibration notes

Companion to `calibration_log.csv`. The CSV holds the numbers; this file records how they
were obtained wherever that isn't obvious from the numbers alone. The last row for a cup
in the CSV is the calibration that is active on the board.

**Method:** two-point, in each cup's own substrate. Sensor raw value (average of 20 s of
readings, 2 s apart) paired with a handheld soil-tester reading, once before watering and
once after. The line through the two points is stored on the Arduino as raw-at-0% and
raw-at-100%.

---

## 2026-10-06

### Cup 1 — calibrated twice; the 13:18 row is correct
The 13:02 row is **invalid**: during that session the sensors for cups 1 and 2 were in each
other's pots. Confirmed from the raw data: the channel-1 sensor did not respond when cup 1
was watered at 13:00–13:02, while the channel-2 sensor dropped to ~300. Sensors were back in
the right pots for the 13:11–13:18 session (channel 1 dropped to ~300 when cup 1 was watered).

### Cup 2 — corrected 14:23 (supersedes the 13:40 row)
- 13:40 row used 591.0 → 0 % as the "before" point. 591.0 was the old default 0 % value typed
  in by hand, not a measurement.
- No "before" capture was ever taken with cup 2's own sensor, because of the swap above.
- **Before point used: 514.0 raw @ 20 % tester** — captured 12:54:51 by the channel-1 sensor
  while it was sitting in cup 2's soil (cup 2's soil, cup 1's sensor).
  Justification: the two sensors read within ~2 raw of each other in identical conditions
  (in air 12:32: 574.4 vs 575.9; 12:33: 557.5 vs 555.5).
- **After point: 348.8 raw @ 60 %** — cup 2's own sensor, captured 13:38:40 (13:40 session).
- Result: 0 % = raw 596.6, 100 % = raw 183.6.

### Cup 3 — 13:27 row confirmed correct by Chris (2026-10-06)
Before point 591.0 raw → 0 % (entered by hand), after point 368.2 raw @ 68 % (captured
13:24:17). Result: 0 % = raw 591.0, 100 % = raw 263.4. Note for the methods section: the
0 % point here is an entered value, not an in-soil capture. (A capture of 544.5 raw was taken
before watering at 13:20:30 but not used.)

### Cup 4 — consider redoing
Before point was taken at 48 % tester (already wet), so the fitted 0 % point (raw 795.7) is
beyond what the sensor can read (~625 max). Cup 4 cannot read below ~30 % even bone dry.

### Cup 8 — corrected 14:37 (supersedes the 14:09 row)
- The 14:09 row's sensor values (545.8, 459.2) were not entered by Chris and don't match any
  capture; the tester values (5 %, 64 %) are correct and were kept.
- Cup 8's sensor wiring dropped out twice during the session (SENSOR_FAULT 13:53:34 and
  14:03:38) and the sensor was evidently reseated: before 14:03 it read ~522 in dry soil
  (capture 13:49:48: 522.7, sd 0.2), after it read ~563.
- **Before point: 563.2 raw @ 5 %** — mean of the 44 readings 14:05:00–14:06:27 (sd 5.6), the
  undisturbed reading after reseating and immediately before watering at ~14:06:28; Chris
  confirmed the 5 % tester reading was taken right before watering.
- **After point: 460.1 raw @ 64 %** — capture 14:07:53 (sd 0.2); stayed 459.8 ± 0.2 through 14:09:58.
- Result: 0 % = raw 571.9, 100 % = raw 397.2.
- Fix the loose wire on cup 8 before the experiment run.
