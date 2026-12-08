# LANOS: Lunar Agricultural Nutrition Optimization Study

Code and sensor logs for the LANOS irrigation system (ERAU PATO Lab). The system has 12 cups, each with a capacitive moisture sensor and a pump, driven by two Arduino boards. A Windows PC logs the data and serves a dashboard.

## Folders

| Folder | What's in it |
|---|---|
| `firmware/original/` | The vendor's original firmware (still to be added, see the README there) |
| `firmware/modified/lanos_irrigation/` | Our final Arduino firmware, flashed 14 Nov 2026 |
| `firmware/modified/early_version_2026-09-29/` | Our first version of the firmware |
| `firmware/relay_test/` | Relay test sketch and its Python driver |
| `firmware/build/` | The compiled firmware for board 1 (cups 1–6) and board 2 (cups 7–12) |
| `pc/` | Logger and dashboard (`lanos_windows.py`), launcher, firmware deploy script |
| `analysis/` | Analysis scripts, pump flow test scripts, figure scripts |
| `data/logs/` | Daily sensor logs, gzip-compressed. Experiment run: 6 Nov 2026 onward |
| `data/failed_try_1_.../` | Logs from the first attempt, 29 Sep – 6 Nov 2026 |

## Running the dashboard

1. Install Python 3 with "Add to PATH" checked.
2. Set the PIN. Either create `pc/pin.txt` containing the PIN (git ignores this file), or set the environment variable `LANOS_PIN`.
3. Run `pc/run_lanos.bat`, then open http://localhost:5000.

## Reading the logs

Each `.csv.gz` file opens directly in Python (`pandas.read_csv("file.csv.gz")`) or with 7-Zip.

Each row has these columns: PC timestamp, COM port, board uptime (s), cup, raw ADC reading, moisture %, pump on (0/1), event.

## Not in this repository

- The dashboard PIN.
- The session key (`.secret`).
- The Cloudflare tunnel token.
