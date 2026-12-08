import sys, time, serial
from serial.tools import list_ports
HINTS = ("arduino", "ch340", "ch910", "usb-serial", "usb serial", "silicon labs", "cp210", "ftdi", "usb-enhanced-serial")
cup, n, ms = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
ports = []
for p in list_ports.comports():
    blob = f"{p.description} {p.manufacturer or ''} {p.hwid or ''}".lower()
    if "bluetooth" in blob: continue
    if any(h in blob for h in HINTS) or "VID:PID=2341" in (p.hwid or ""):
        ports.append(p.device)
print("ports:", ports)
sers = {p: serial.Serial(p, 9600, timeout=0.05) for p in ports}
partial = {p: "" for p in ports}
log = []
def pump_lines():
    # read whole lines per port so a row split across reads is not lost
    for p, s in sers.items():
        partial[p] += s.read(1000).decode(errors="replace")
        *done, partial[p] = partial[p].split("\n")
        log.extend((time.time(), p, l.strip()) for l in done)
def mine(l):
    f = l.split(",")
    return "MANUAL" in l and any(x.strip() == str(cup) for x in f[1:4])
time.sleep(4)
for s in sers.values(): s.reset_input_buffer()
for i in range(n):
    start = len(log)
    for s in sers.values(): s.write(f"RUN,{cup},{ms}\n".encode())
    t0 = time.time()
    while time.time() - t0 < ms / 1000 + 2.0:
        pump_lines()
        if any(mine(l) and "MANUAL_OFF" in l for _, _, l in log[start:]): break
    time.sleep(0.4)
t1 = time.time()
while time.time() - t1 < 1.5: pump_lines()
for s in sers.values(): s.write(f"RUN,{cup},0\n".encode()); s.close()
rows = [(t, l) for t, _, l in log if mine(l)]
ons = sum("MANUAL_ON" in l for _, l in rows); offs = sum("MANUAL_OFF" in l for _, l in rows)
print(f"cup {cup}: {n} runs of {ms} ms sent; MANUAL_ON rows {ons}, MANUAL_OFF rows {offs}")
for t, l in rows: print(" ", l)
