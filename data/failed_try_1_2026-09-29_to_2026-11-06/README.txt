Failed try 1 - archived 2026-11-06 11:04 at Chris's request; a new run starts after this.

Contents: every daily log (lanos_YYYY-MM-DD.csv), the suspect-row lists, calibration_log.csv and
calibration_notes.md as they were, and the app's log (app.log). Nothing was deleted.

Known problems with this data (see LANOS_HANDOFF.md for details):
- 9/29 and 10/6 before 12:30: sensors unplugged -> floating readings; pumps ran on garbage.
- Board 2's USB link dropped characters until 11/6 ~11:00 (cable replaced). Before line checksums
  (10/6 ~16:27) damaged rows could reach the CSV: see the *_suspect_rows.csv files.
- Pump switching crashed the boards repeatedly (relay/motor noise), incl. scrambled EEPROM on 11/5.
- 10/15 18:06-18:48: over-watering of cups 5, 7, 2 (unmatched sensor response).
- Moisture % is on the handheld tester's relative scale (reads ~75% in water), not VWC.
