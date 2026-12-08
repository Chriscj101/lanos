#!/usr/bin/env python3
# Drives relay_test.ino: pulses one pin, watches for OFF. If OFF doesn't come back within
# 1 s, resets the board (DTR) so the relay can't stay on.   python run_relay_test.py COM5 2 [ms]
import sys, time
import serial

port, pin = sys.argv[1], int(sys.argv[2])
ms = int(sys.argv[3]) if len(sys.argv) > 3 else 500
with serial.Serial(port, 9600, timeout=0.1) as s:
    time.sleep(2.5)                                  # board resets on open; wait for READY
    print(s.read(500).decode(errors="replace").strip())
    s.reset_input_buffer()
    t0 = time.time()
    s.write(f"P{pin},{ms}\n".encode())
    seen, got_off = "", False
    while time.time() - t0 < 1.5:                    # 0.5 s pulse + margin
        seen += s.read(200).decode(errors="replace")
        if f"OFF {pin}" in seen:
            got_off = True
            break
    if not got_off:
        s.dtr = False; time.sleep(0.1); s.dtr = True  # force a reset -> relay off
        print(f"!! no OFF within 1.5 s - board RESET to release the relay. Output was: {seen!r}")
    else:
        took = time.time() - t0
        # a reply far faster than the pulse means the board glitched (seen on 10/6)
        tag = "pulse OK" if took >= ms / 1000 * 0.8 else "!! GLITCH (OFF came back too early)"
        print(f"{tag} in {took:.2f} s: {seen.strip()!r}")
    after = ""
    t1 = time.time()
    while time.time() - t1 < 4:                      # does it keep running afterwards?
        after += s.read(200).decode(errors="replace")
    alive = after.count("ALIVE")
    print(f"next 4 s: {alive} ALIVE lines ({'board running normally' if alive >= 3 else 'board NOT running normally'})")
    print("raw:", after.strip().replace("\r\n", " | ")[:300])
