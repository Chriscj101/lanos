#!/usr/bin/env python3
# Pump run time per cup per day, from the board's own ON/OFF events (board clock, so it is
# the real relay time). Also lists runs that never logged an OFF (board crashed/reset with the
# pump on - the real duration is unknown, at least until the board's next sign of life).
#
#   python pump_usage.py                 all days
#   python pump_usage.py 2026-10-15      one day, with every run listed

import csv, glob, os, sys
from collections import defaultdict

DATA_DIR = os.path.join(os.path.expanduser("~"), "Documents", "LANOS-data")
ON  = {"PUMP_ON": "auto", "MANUAL_ON": "manual"}
OFF = {"PUMP_OFF", "MANUAL_OFF"}


def day_runs(path):
    open_run = {}                 # (port, cup) -> (timestamp, board_t, kind)
    last_t = {}                   # port -> last board clock seen
    runs, orphans = [], []
    for r in csv.DictReader(open(path, newline="")):
        port = r["port"]
        try:
            t, cup = float(r["arduino_time_s"]), int(r["cup"])
        except ValueError:
            continue
        if not 1 <= cup <= 12:
            continue
        if port in last_t and t < last_t[port] - 1 and t < 3:
            # board rebooted: anything still "on" for this port never logged its OFF
            for key in [k for k in open_run if k[0] == port]:
                ts, t0, kind = open_run.pop(key)
                orphans.append((ts, key[1], kind, last_t[port] - t0, r["timestamp"]))
        last_t[port] = t
        ev = r["event"]
        if ev in ON:
            open_run[(port, cup)] = (r["timestamp"], t, ON[ev])
        elif ev in OFF and (port, cup) in open_run:
            ts, t0, kind = open_run.pop((port, cup))
            if 0 <= t - t0 < 60:
                runs.append((ts, cup, kind, t - t0))
    for (port, cup), (ts, t0, kind) in open_run.items():
        orphans.append((ts, cup, kind, last_t[port] - t0, "end of file"))
    return runs, orphans


def main():
    files = sorted(glob.glob(os.path.join(DATA_DIR, "lanos_2026-*.csv")))
    files = [f for f in files if "suspect" not in f]
    one = sys.argv[1] if len(sys.argv) > 1 else None
    if one:
        files = [f for f in files if one in f]
    print("day          cup:  seconds pumped (runs)  [auto+manual]")
    for f in files:
        runs, orphans = day_runs(f)
        day = os.path.basename(f)[6:16]
        tot = defaultdict(float); n = defaultdict(int)
        for _, cup, _, d in runs:
            tot[cup] += d; n[cup] += 1
        cells = "  ".join(f"{c}:{tot[c]:.1f}s({n[c]})" for c in sorted(tot)) or "no pumping"
        print(f"{day}  {cells}")
        for ts, cup, kind, at_least, ended in orphans:
            print(f"    !! cup {cup} {kind} run at {ts[11:19]} never logged OFF "
                  f"(board alive {at_least:.1f}s more, then {ended})")
        if one:
            for ts, cup, kind, d in runs:
                print(f"    {ts[11:19]} cup {cup:2d} {kind:6s} {d:.2f}s")


if __name__ == "__main__":
    main()
