# Runs one pump continuously for `secs` by re-sending RUN,<cup>,500 every 0.25 s.
# A RUN while the pump is already on only restarts its 0.5 s timer (relay never opens),
# so the pump stays on. If this script dies, the board's own timer stops it within 0.5 s.
import sys, time, serial
from serial.tools import list_ports
HINTS = ("arduino", "ch340", "ch910", "usb-serial", "usb serial", "silicon labs", "cp210", "ftdi", "usb-enhanced-serial")
cup, secs = int(sys.argv[1]), float(sys.argv[2])
ports = [p.device for p in list_ports.comports()
         if "bluetooth" not in f"{p.description} {p.manufacturer or ''} {p.hwid or ''}".lower()
         and (any(h in f"{p.description} {p.manufacturer or ''} {p.hwid or ''}".lower() for h in HINTS)
              or "VID:PID=2341" in (p.hwid or ""))]
print("ports:", ports)
sers = [serial.Serial(p, 9600, timeout=0.02) for p in ports]
time.sleep(4)
buf = ""
for s in sers: s.reset_input_buffer()
def send(cmd):
    for s in sers: s.write((cmd + "\n").encode())
t0 = time.time()
try:
    while time.time() - t0 < secs:
        send(f"RUN,{cup},500")
        nxt = time.time() + 0.25
        while time.time() < nxt:
            for s in sers: buf += s.read(500).decode(errors="replace")
finally:
    send(f"RUN,{cup},0")
    t_stop = time.time()
    end = time.time() + 1.5
    while time.time() < end:
        for s in sers: buf += s.read(500).decode(errors="replace")
    for s in sers: s.close()
rows = [l.strip() for l in buf.splitlines() if "MANUAL" in l and l.split(",")[1:2] == [str(cup)]]
offs = [l for l in rows if "MANUAL_OFF" in l]
print(f"cup {cup}: ran continuously for {t_stop - t0:.2f} s (PC clock); "
      f"MANUAL_ON rows {sum('MANUAL_ON' in l for l in rows)}, MANUAL_OFF rows {len(offs)}")
print("off rows:", offs)
