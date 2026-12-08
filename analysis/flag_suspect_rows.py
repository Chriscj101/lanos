#!/usr/bin/env python3
# Flags rows in a LANOS daily CSV that were probably damaged in transit over USB.
# Writes <name>_suspect_rows.csv next to it; the original data file is never modified.
#
#   python flag_suspect_rows.py 2026-10-06
#
# Only matters for data logged before line checksums (firmware of 10/6 ~16:27); after
# that, damaged lines are rejected before they reach the CSV.

import csv, os, sys
from collections import Counter, defaultdict

DATA_DIR = os.path.join(os.path.expanduser("~"), "Documents", "LANOS-data")
SPIKE = 80          # raw jump vs both neighbours that agree with each other
AGREE = 20


def main(day):
    src = os.path.join(DATA_DIR, f"lanos_{day}.csv")
    rows = list(csv.DictReader(open(src, newline="")))

    # which board is on each port = the cups it mostly reports
    board_of = {}
    for port, cups in _cups_by_port(rows).items():
        lows = sum(n for c, n in cups.items() if 1 <= c <= 6)
        board_of[port] = 1 if lows > sum(cups.values()) / 2 else 2

    flags = defaultdict(list)          # row index -> reasons
    last_t = {}
    by_cup = defaultdict(list)         # (port, cup) -> row indices (plain readings only)
    for i, r in enumerate(rows):
        port = r["port"]
        try:
            t, cup = float(r["arduino_time_s"]), int(r["cup"])
            raw, pct = float(r["raw"]), float(r["moisture_pct"])
        except ValueError:
            flags[i].append("unparseable"); continue
        lo = 1 if board_of.get(port) == 1 else 7
        if not lo <= cup <= lo + 5:
            flags[i].append(f"cup {cup} is not on this board")
        if not 0 <= raw <= 1023:
            flags[i].append(f"raw {raw} impossible")
        if not 0 <= pct <= 100:
            flags[i].append(f"moisture {pct} impossible")
        if port in last_t and t < last_t[port] - 1 and t > 3:
            # board clock went backwards but not to a boot value: digits were lost
            flags[i].append(f"board clock jumped {last_t[port]} -> {t}")
        last_t[port] = t
        if not r["event"]:
            by_cup[(port, cup)].append(i)

    for idx in by_cup.values():
        for a, b, c in zip(idx, idx[1:], idx[2:]):
            ra, rb, rc = (float(rows[k]["raw"]) for k in (a, b, c))
            if abs(ra - rc) <= AGREE and abs(rb - ra) > SPIKE and abs(rb - rc) > SPIKE:
                flags[b].append(f"raw spike {ra} -> {rb} -> {rc}")

    out = os.path.join(DATA_DIR, f"lanos_{day}_suspect_rows.csv")
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["data_row", "timestamp", "port", "arduino_time_s", "cup", "raw", "event", "reasons"])
        for i in sorted(flags):
            r = rows[i]
            # data_row = line number in the CSV counting the header as line 1
            w.writerow([i + 2, r["timestamp"], r["port"], r["arduino_time_s"], r["cup"],
                        r["raw"], r["event"], "; ".join(flags[i])])
    print(f"{len(flags)} suspect rows of {len(rows)} -> {out}")
    print(Counter(reason.split(" ")[0] + " " + reason.split(" ")[1]
                  for v in flags.values() for reason in v).most_common())


def _cups_by_port(rows):
    seen = defaultdict(Counter)
    for r in rows:
        try:
            seen[r["port"]][int(r["cup"])] += 1
        except ValueError:
            pass
    return seen


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "2026-10-06")
