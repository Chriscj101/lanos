#!/usr/bin/env python3
# L.A.N.O.S. - Windows version with PIN lock.
# Logger + dashboard in one script. Safe to expose through Cloudflare Tunnel.
#
#   pip install pyserial flask
#   python lanos_windows.py
#
# Close the Arduino IDE Serial Monitor first - only one program can hold a COM port.

import csv, json, os, re, secrets, threading, time
from collections import defaultdict, deque
from datetime import datetime, timedelta

import serial
from serial.tools import list_ports
from flask import (Flask, jsonify, render_template_string, request,
                   session, redirect, url_for)

# ---------------------------------------------------------------- settings
PIN         = os.environ.get("LANOS_PIN") or open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pin.txt")).read().strip()  # pin.txt is not in git

DATA_DIR    = os.path.join(os.path.expanduser("~"), "Documents", "LANOS-data")
BAUD        = 9600
NUM_CUPS    = 12
START_BELOW = 40.0    # must match the Arduino sketch
STOP_AT     = 60.0
HISTORY_H   = 12
STALE_MIN   = 2
FAULT_LOW   = 150     # raw outside this band = loose/unpowered/floating sensor;
FAULT_HIGH  = 680     # must match FAULT_LOW / FAULT_HIGH in the sketch
BOARD_SILENT_S = 5    # a board sends 6 rows every 2 s; this long silent = hung, reset it.
                      # 10/6 16:37 board 2 hung with cup 9's relay ON and its own watchdog did
                      # NOT fire - this reset is what stopped the pump. Keep it short.
PORT_HINTS  = ("arduino", "ch340", "ch910", "usb-serial", "usb serial",
               "silicon labs", "cp210", "ftdi", "usb-enhanced-serial")

MAX_TRIES   = 5       # failed PIN entries before a lockout
LOCKOUT_MIN = 15      # how long that lockout lasts

write_lock = threading.Lock()
state_lock = threading.Lock()

# Live state fed by the serial readers (the CSV stays the record of truth).
open_ports = {}                          # port -> Serial, for sending commands
port_cups  = defaultdict(set)            # port -> cups seen on it
live_raw   = defaultdict(lambda: deque(maxlen=60))  # cup -> (time, raw), last ~2 min
calib      = {}                          # cup -> (dry, wet) as reported by the board
paused     = set()                       # cups whose pump is held off for calibration
hold       = {}                          # port -> True if "pause all watering" is on
pulse_ms   = {}                          # port -> automatic pulse length the board reports
board_day  = {}                          # port -> the date (yyyymmdd) the board's daily usage is for
used_ms    = {}                          # cup -> ms pumped today, as the board counts it
DAILY_S    = 5                           # must match DAILY_MS in the sketch
HOLD_FILE  = os.path.join(DATA_DIR, "hold.json")   # what *you* last chose: paused or not
ARMED_FILE = os.path.join(DATA_DIR, "armed.json")  # what you chose per cup: automatic on/off
last_fix   = {}                          # cup -> time we last re-sent its calibration/arming
# Second daily-limit check, counted on the PC from the logged pump ON/OFF rows. A board
# crash can scramble its own counter (11/22: cup 5 got 9 s), the PC's count survives it.
pc_used    = {}                          # cup -> ms pumped today, as the PC counts it
pc_on      = {}                          # cup -> board clock (s) of an ON still waiting for its OFF
pc_day     = None
PC_ASSUME_MS = 500                       # an ON with no OFF (crash) counts as the max run
PUMP_ONS   = ("PUMP_ON", "MANUAL_ON")
PUMP_OFFS  = ("PUMP_OFF", "MANUAL_OFF")
manual_ev  = {}                          # cup -> (time, "MANUAL_ON"/"MANUAL_OFF") last seen

ROW_RE = re.compile(r"^\d+(\.\d+)?,\d+,\d+(\.\d+)?,\d+(\.\d+)?,[01],[A-Z_]*$")
CK_RE  = re.compile(r"^(.*)\*([0-9A-F]{2})$")
rejected = defaultdict(int)              # port -> lines dropped for a bad checksum


def checked(line):
    """Payload of a line whose *HH checksum (XOR of all chars) matches, else None."""
    m = CK_RE.match(line)
    if not m:
        return None
    ck = 0
    for ch in m[1]:
        ck ^= ord(ch)
    return m[1] if ck == int(m[2], 16) else None


CAL_RE = re.compile(r"#CAL,(\d+),(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)(?:,([01]))?$")
_last_getcal = [0.0]


# ---------------------------------------------------------------- logging
def find_ports():
    """COM ports that look like an Arduino. Skips Bluetooth virtual ports."""
    found = []
    for p in list_ports.comports():
        blob = f"{p.description} {p.manufacturer or ''} {p.hwid or ''}".lower()
        if "bluetooth" in blob:
            continue
        if any(h in blob for h in PORT_HINTS) or "VID:PID=2341" in (p.hwid or ""):
            found.append(p.device)
    return found


def log_path():
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, datetime.now().strftime("lanos_%Y-%m-%d.csv"))


def write_row(port, line):
    path = log_path()
    new = not os.path.exists(path)
    with write_lock:
        with open(path, "a", newline="", buffering=1) as f:
            if new:
                f.write("timestamp,port,arduino_time_s,cup,raw,moisture_pct,pump,event\n")
            f.write(f"{datetime.now().isoformat(timespec='seconds')},{port},{line}\n")


def pc_count(cup, event, board_t, day):
    """Add one pump ON/OFF row to the PC's own count of today's pumping."""
    global pc_day
    with state_lock:
        if day != pc_day:
            pc_day = day
            pc_used.clear()
            pc_on.clear()
        if event in PUMP_ONS:
            pc_used[cup] = pc_used.get(cup, 0) + PC_ASSUME_MS
            pc_on[cup] = board_t
        elif event in PUMP_OFFS and cup in pc_on:
            dur = (board_t - pc_on.pop(cup)) * 1000
            if 0 <= dur <= PC_ASSUME_MS:
                pc_used[cup] -= PC_ASSUME_MS - max(dur, 200)


def pc_capped(cup):
    """True once another automatic pulse would go over the daily limit. Call with state_lock held."""
    pulse = max(pulse_ms.values(), default=PC_ASSUME_MS)
    return pc_day == datetime.now().date() and pc_used.get(cup, 0) + pulse > DAILY_S * 1000


def load_pc_count():
    """Rebuild today's count from today's log so a restart of this app doesn't reset it."""
    path = log_path()
    today = datetime.now().date()
    n = 0
    try:
        with open(path, encoding="ascii", errors="ignore") as f:
            for line in f:
                if "_O" not in line:
                    continue
                p = line.rstrip("\n").split(",")
                if len(p) == 8 and (p[7] in PUMP_ONS or p[7] in PUMP_OFFS):
                    try:
                        pc_count(int(p[3]), p[7], float(p[2]), today)
                        n += 1
                    except ValueError:
                        continue
    except OSError:
        pass
    with state_lock:
        if pc_day is None:
            globals()["pc_day"] = today
        used = {c: round(v / 1000, 1) for c, v in sorted(pc_used.items())}
    print(f"PC daily count rebuilt from {n} pump rows: {used}", flush=True)


def handle_line(port, line):
    if line.startswith("time_s"):
        # board just (re)booted: it has forgotten any calibration pause
        with state_lock:
            paused.difference_update(port_cups[port])
        return
    if line.endswith(("#HOLD,0", "#HOLD,1")):
        with state_lock:
            hold[port] = line.endswith("1")
        return
    m = re.search(r"#PULSE,(\d+)$", line)
    if m:
        with state_lock:
            pulse_ms[port] = int(m[1])
        return
    m = re.search(r"#DAY,(\d+)$", line)
    if m:
        with state_lock:
            board_day[port] = int(m[1])
        return
    m = re.search(r"#USED,(\d+),(\d+)$", line)
    if m:
        with state_lock:
            used_ms[int(m[1])] = int(m[2])
        return
    m = CAL_RE.search(line)      # search: reset garbage can precede it on one line
    if m:
        with state_lock:
            calib[int(m[1])] = (float(m[2]), float(m[3]), m[4] == "1")
            port_cups[port].add(int(m[1]))
        return
    if not ROW_RE.match(line):
        return
    write_row(port, line)
    board_t, cup, raw, pct, pump, event = line.split(",")
    cup = int(cup)
    if event in PUMP_ONS or event in PUMP_OFFS:
        try:
            pc_count(cup, event, float(board_t), datetime.now().date())
        except ValueError:
            pass
    note_row(datetime.now(), cup, raw, float(pct), pump == "1", event)
    with state_lock:
        port_cups[port].add(cup)
        live_raw[cup].append((time.time(), float(raw)))
        if event == "PAUSED":
            paused.add(cup)
        elif event == "RESUMED":
            paused.discard(cup)
        elif event in ("MANUAL_ON", "MANUAL_OFF"):
            manual_ev[cup] = (time.time(), event)
    if event == "SAFETY_CUTOFF":
        # the board switched this cup to monitor-only on purpose - make that the choice on
        # record, or board_keeper would "restore" automatic watering
        set_desired_armed(cup, False)


def send_command(cmd):
    """Send a command line to every board; each ignores cups that aren't its own."""
    for port, ser in list(open_ports.items()):
        try:
            ser.write((cmd + "\n").encode())
        except (serial.SerialException, OSError) as e:
            print(f"[{port}] write failed ({e})", flush=True)


def read_port(port):
    """Reads one port until it disappears from Windows; port_watcher restarts it if it returns."""
    while True:
        try:
            with serial.Serial(port, BAUD, timeout=1) as ser:   # short, so the silence check runs often
                print(f"[{port}] connected", flush=True)
                open_ports[port] = ser
                with state_lock:
                    # COM numbers get reassigned on replug - forget which cups this
                    # port had; the board will tell us again
                    port_cups.pop(port, None)
                # opening the port may or may not reset the board - ask for its
                # calibration once it has had time to boot either way
                threading.Timer(3, lambda: ser.is_open and ser.write(b"GETCAL\n")).start()
                prev = None
                last_row = time.time()
                pinned = 0                       # consecutive rows reading full-scale 1023
                while True:
                    raw = ser.readline().decode("ascii", errors="ignore")
                    # boards spit NUL bytes while resetting - keep printable chars only
                    line = "".join(ch for ch in raw if " " <= ch <= "~").strip()
                    # the USB driver can replay one buffered line thousands of times on
                    # connect; real rows carry the board clock, so repeats are never genuine
                    if line and line != prev:
                        payload = checked(line)
                        if payload is None:
                            # damaged in transit (or a board on pre-checksum firmware) -
                            # never let it into the data
                            rejected[port] += 1
                            print(f"[{port}] rejected #{rejected[port]}: {line[:80]!r}", flush=True)
                        else:
                            handle_line(port, payload)
                            if ROW_RE.match(payload):
                                last_row = time.time()
                                pinned = pinned + 1 if float(payload.split(",")[2]) >= 1020 else 0
                    prev = line
                    # Reopening the port resets the board, and a reset switches every relay
                    # off. 10/6: board 1 hung mid pump run; board 2's inputs stuck at 1023.
                    if time.time() - last_row > BOARD_SILENT_S:
                        raise serial.SerialException(f"no data for {BOARD_SILENT_S} s - resetting board")
                    if pinned >= 30:             # every cup at full scale for ~10 s
                        raise serial.SerialException("all inputs stuck at 1023 - resetting board")
        except (serial.SerialException, OSError) as e:
            open_ports.pop(port, None)
            with state_lock:
                hold.pop(port, None)
                pulse_ms.pop(port, None)
                board_day.pop(port, None)
            if port not in find_ports():
                print(f"[{port}] unplugged ({e}) - will pick it up again if it returns", flush=True)
                return
            print(f"[{port}] lost ({e}) - retrying in 5s", flush=True)
            time.sleep(5)


def desired_hold():
    """Paused unless you've explicitly resumed - so a missing/unreadable file fails safe."""
    try:
        with open(HOLD_FILE) as f:
            return bool(json.load(f)["paused"])
    except (OSError, ValueError, KeyError, TypeError):
        return True


def set_desired_hold(paused):
    tmp = HOLD_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"paused": paused, "set": datetime.now().isoformat(timespec="seconds")}, f)
    os.replace(tmp, HOLD_FILE)


def load_desired_armed():
    try:
        with open(ARMED_FILE) as f:
            return {int(k): bool(v) for k, v in json.load(f).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def set_desired_armed(cup, on):
    d = load_desired_armed()
    d[cup] = bool(on)
    tmp = ARMED_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({str(k): v for k, v in sorted(d.items())}, f, indent=1)
    os.replace(tmp, ARMED_FILE)


def check_board_settings():
    """A board that crashes can scramble its own saved settings (10/15 & 11/5: cups 8-12 came
    back with default or zeroed calibrations and wrong on/off). calibration_log.csv and
    armed.json are the record of what you set; put back anything that doesn't match."""
    sources = cal_sources()
    want_armed = load_desired_armed()
    with state_lock:
        reported = dict(calib)
        cup_port = {c: p for p, cs in port_cups.items() for c in cs}
        capped = {c for c in reported if pc_capped(c)}
    for cup, (dry, wet, armed) in reported.items():
        port = cup_port.get(cup)
        ser = open_ports.get(port) if port else None
        want = want_armed.get(cup)
        cap = bool(want) and cup in capped      # your choice is "on", but today's limit is used up
        if cap:
            want = False                        # monitor-only until midnight; armed.json untouched,
                                                # so the next day's check switches it back on
        if ser is None or (not cap and time.time() - last_fix.get(cup, 0) < 60):
            continue
        src = sources.get(cup)
        cmds = []
        if src and (abs(dry - src["dry"]) > 0.2 or abs(wet - src["wet"]) > 0.2):
            cmds.append(f"CAL,{cup},{src['dry']:.1f},{src['wet']:.1f}")   # also arms the cup
            if want is False:
                cmds.append(f"ARM,{cup},0")
            print(f"[{port}] cup {cup} calibration on board {dry}/{wet} != log "
                  f"{src['dry']}/{src['wet']} - restoring", flush=True)
        elif cap and armed:
            cmds.append(f"ARM,{cup},0")
            print(f"[{port}] cup {cup} has used today's {DAILY_S} s (PC count "
                  f"{pc_used.get(cup, 0) / 1000:.1f} s) - monitor-only until midnight", flush=True)
        elif want is not None and armed != want:
            cmds.append(f"ARM,{cup},{1 if want else 0}")
            print(f"[{port}] cup {cup} automatic watering {'on' if armed else 'off'} on board, "
                  f"you chose {'on' if want else 'off'} - restoring", flush=True)
        if cmds:
            last_fix[cup] = time.time()
            try:
                for c in cmds:
                    ser.write((c + "\n").encode())
                    time.sleep(0.3)
            except (serial.SerialException, OSError):
                pass


def board_keeper():
    """Every 15 s, per connected board: give it today's date (that's what resets the
    daily limit at midnight), and make its pause state match yours. A board that was
    unplugged or rebooted otherwise comes back with whatever it last saved - on 10/6
    board 1 came back 'watering on' and nothing re-paused it."""
    while True:
        time.sleep(15)
        today = int(datetime.now().strftime("%Y%m%d"))
        want = desired_hold()
        with state_lock:
            ports = list(open_ports)
            days = dict(board_day)
            holds = dict(hold)
        try:
            # before DAY: a board that just rebooted won't water until it knows the date,
            # so a used-up cup gets switched off before it could start again
            check_board_settings()
        except Exception as e:                   # never let a bad file stop the keeper
            print(f"[keeper] settings check failed: {e}", flush=True)
        for port in ports:
            ser = open_ports.get(port)
            if ser is None:
                continue
            try:
                if days.get(port) != today:
                    ser.write(f"DAY,{today}\n".encode())
                if port in holds and holds[port] != want:
                    print(f"[{port}] watering is {'ON' if not holds[port] else 'PAUSED'} on the "
                          f"board but you chose {'PAUSED' if want else 'ON'} - fixing", flush=True)
                    ser.write(f"HOLDALL,{1 if want else 0}\n".encode())
            except (serial.SerialException, OSError):
                pass


def port_watcher():
    readers = {}                       # port -> reader thread
    threading.Thread(target=board_keeper, daemon=True).start()
    while True:
        for p in find_ports():
            t = readers.get(p)
            if t is None or not t.is_alive():
                print(f"[{p}] found", flush=True)
                t = threading.Thread(target=read_port, args=(p,), daemon=True)
                t.start()
                readers[p] = t
        time.sleep(10)


# ---------------------------------------------------------------- app + auth
app = Flask(__name__)

# Persist the signing key so phones stay logged in across restarts.
_key_file = os.path.join(DATA_DIR, ".secret")
os.makedirs(DATA_DIR, exist_ok=True)
if os.path.exists(_key_file):
    app.secret_key = open(_key_file).read().strip()
else:
    app.secret_key = secrets.token_hex(32)
    with open(_key_file, "w") as f:
        f.write(app.secret_key)

app.permanent_session_lifetime = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"   # no cross-site POSTs with the cookie

_attempts = defaultdict(lambda: [0, None])   # ip -> [fail count, locked until]


@app.before_request
def require_pin():
    if request.endpoint in ("login", "static"):
        return
    if not session.get("ok"):
        return redirect(url_for("login"))


LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>L.A.N.O.S.</title>
<style>
 *{box-sizing:border-box}
 html{-webkit-text-size-adjust:100%}
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
      background:#11161c;color:#e6edf3;font:16px system-ui,-apple-system,"Segoe UI",sans-serif}
 form{background:#1a222b;border:1px solid #2b3641;border-radius:10px;padding:28px 26px;
      width:min(290px,calc(100vw - 32px));text-align:center}
 h1{font-size:16px;margin:0 0 4px;letter-spacing:.4px}
 p{font-size:13px;color:#8b9aa8;margin:0 0 18px}
 input{width:100%;padding:12px;font-size:22px;text-align:center;letter-spacing:7px;
       border-radius:6px;border:1px solid #2b3641;background:#11161c;color:#e6edf3;
       margin-bottom:12px}
 button{width:100%;padding:11px;font-size:15px;border:0;border-radius:6px;
        background:#2f81f7;color:#fff;font-weight:600}
 .err{color:#f85149;font-size:13px;margin-top:12px}
</style></head><body>
<form method="post">
  <h1>L.A.N.O.S.</h1><p>Irrigation monitor</p>
  <input name="pin" type="password" inputmode="numeric" autocomplete="current-password"
         placeholder="PIN" autofocus>
  <button type="submit">Unlock</button>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
</form></body></html>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    ip = request.headers.get("CF-Connecting-IP", request.remote_addr or "?")
    rec = _attempts[ip]
    error = None

    if rec[1] and datetime.now() < rec[1]:
        left = int((rec[1] - datetime.now()).total_seconds() / 60) + 1
        return render_template_string(
            LOGIN_PAGE, error=f"Too many tries. Locked {left} more min."), 429

    if request.method == "POST":
        if secrets.compare_digest(request.form.get("pin", ""), PIN):
            session.permanent = True
            session["ok"] = True
            _attempts.pop(ip, None)
            return redirect(url_for("index"))
        rec[0] += 1
        time.sleep(1)                      # slow down guessing
        if rec[0] >= MAX_TRIES:
            rec[1] = datetime.now() + timedelta(minutes=LOCKOUT_MIN)
            print(f"[auth] {ip} locked out after {rec[0]} bad PINs", flush=True)
            error = f"Too many tries. Locked {LOCKOUT_MIN} min."
        else:
            error = f"Wrong PIN. {MAX_TRIES - rec[0]} tries left."

    return render_template_string(LOGIN_PAGE, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- data
# What the dashboard shows, kept in memory as rows arrive. (It used to re-read the last two
# daily CSVs on every request; once each day's file reached ~25 MB that took 120 s and the
# page never loaded - 10/15.) At startup only the tail of the newest log is replayed.
recent_lock = threading.Lock()
latest_row  = {}                                   # cup -> {_ts, _pct, _pump, raw}
hist_pts    = defaultdict(lambda: deque(maxlen=240))   # cup -> [HH:MM, pct], newest last
recent_ev   = deque(maxlen=500)                    # (timestamp, cup, event)
soaking_set = set()                                # cups mid pulse-and-soak cycle
SOAK_END    = {"CYCLE_DONE", "SAFETY_CUTOFF", "DAILY_LIMIT", "HOLD_ON", "PAUSED",
               "DISARMED", "SENSOR_FAULT", "MANUAL_ON"}
STARTUP_TAIL_BYTES = 4_000_000                     # ~2 h of rows: plenty for the sparklines


def note_row(ts, cup, raw, pct, pump, event):
    with recent_lock:
        latest_row[cup] = {"_ts": ts, "_pct": pct, "_pump": pump, "raw": raw}
        hist_pts[cup].append([ts.strftime("%H:%M"), round(pct, 1)])
        if event:
            recent_ev.append((ts, cup, event))
            if event == "PUMP_ON":
                soaking_set.add(cup)
            elif event in SOAK_END:
                soaking_set.discard(cup)


def load_recent():
    """Replay the end of the newest log file(s) so the page isn't empty after a restart."""
    files = sorted(
        os.path.join(DATA_DIR, f) for f in os.listdir(DATA_DIR)
        if re.fullmatch(r"lanos_\d{4}-\d\d-\d\d\.csv", f))[-2:]
    budget, chunks = STARTUP_TAIL_BYTES, []
    for path in reversed(files):                   # newest first, until the budget is spent
        if budget <= 0:
            break
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                start = max(0, size - budget)
                f.seek(start)
                data = f.read().decode("ascii", errors="ignore")
            if start:
                data = data.split("\n", 1)[-1]     # drop the partial first line
            chunks.append(data)
            budget -= size - start
        except OSError:
            continue
    n = 0
    for data in reversed(chunks):                  # oldest first
        for line in data.splitlines():
            p = line.split(",")
            if len(p) != 8 or p[0] == "timestamp":
                continue
            try:
                cup = int(p[3])
                if 1 <= cup <= NUM_CUPS:
                    note_row(datetime.fromisoformat(p[0]), cup, p[4], float(p[5]),
                             p[6] == "1", p[7])
                    n += 1
            except ValueError:
                continue
    print(f"Loaded {n} recent rows for the dashboard", flush=True)


NAMES_FILE = os.path.join(DATA_DIR, "cup_names.json")
CAL_LOG    = os.path.join(DATA_DIR, "calibration_log.csv")


def load_names():
    try:
        with open(NAMES_FILE) as f:
            return {int(k): v for k, v in json.load(f).items()}
    except (OSError, ValueError):
        return {}


def save_names(names):
    tmp = NAMES_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({str(k): v for k, v in sorted(names.items())}, f, indent=1)
    os.replace(tmp, NAMES_FILE)


def cup_arg(data):
    try:
        cup = int(data.get("cup"))
    except (TypeError, ValueError):
        return None
    return cup if 1 <= cup <= NUM_CUPS else None


@app.route("/api/name", methods=["POST"])
def set_name():
    data = request.get_json(silent=True) or {}
    cup = cup_arg(data)
    if cup is None:
        return jsonify(error="bad cup"), 400
    name = " ".join(str(data.get("name", "")).split())[:40]
    names = load_names()
    if name:
        names[cup] = name
    else:
        names.pop(cup, None)
    save_names(names)
    return jsonify(ok=True, name=name)


def cal_sources():
    """Latest calibration_log row per cup: the measurements the board's numbers came from."""
    out = {}
    try:
        with open(CAL_LOG, newline="") as f:
            for r in csv.DictReader(f):
                try:
                    out[int(r["cup"])] = {
                        "time": r["timestamp"].replace("T", " ")[:16],
                        "raw1": float(r["raw_before"]), "pct1": float(r["tester_before_pct"]),
                        "raw2": float(r["raw_after"]), "pct2": float(r["tester_after_pct"]),
                        "dry": float(r["raw_at_0pct"]), "wet": float(r["raw_at_100pct"])}
                except (KeyError, ValueError, TypeError):
                    continue
    except OSError:
        pass
    return out


@app.route("/api/live")
def live():
    with state_lock:
        out = {}
        now = time.time()
        for c in range(1, NUM_CUPS + 1):
            # last 10 s only, so a disconnected board shows nothing rather than old values
            vals = [r for t, r in live_raw.get(c, []) if now - t <= 10]
            out[c] = {"raw": vals[-1] if vals else None,
                      "avg": round(sum(vals) / len(vals), 1) if vals else None,
                      "spread": round(max(vals) - min(vals), 1) if vals else None,
                      "cal": calib.get(c), "paused": c in paused}
        missing = any(live_raw.get(c) and c not in calib for c in range(1, NUM_CUPS + 1))
    if missing and time.time() - _last_getcal[0] > 10:
        _last_getcal[0] = time.time()
        send_command("GETCAL")
    # attach the logged measurements, but only if they produce what the board actually holds
    for c, src in cal_sources().items():
        cal = out.get(c, {}).get("cal")
        if cal and abs(cal[0] - src["dry"]) <= 0.2 and abs(cal[1] - src["wet"]) <= 0.2:
            out[c]["src"] = src
    return jsonify(out)


BASELINE_FILE = os.path.join(DATA_DIR, "cal_baseline.json")


def load_baseline():
    """Starting ("before watering") sensor readings for the run's calibration, per cup."""
    try:
        with open(BASELINE_FILE) as f:
            return {int(k): v for k, v in json.load(f).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_baseline(b):
    tmp = BASELINE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({str(k): v for k, v in sorted(b.items())}, f, indent=1)
    os.replace(tmp, BASELINE_FILE)


@app.route("/api/baseline")
def get_baseline():
    return jsonify({str(k): v for k, v in load_baseline().items()})


@app.route("/api/baseline", methods=["POST"])
def set_baseline():
    """{cups: [..], overwrite: bool}  -> record each cup's average of the last 20 s
       {cup: n, raw: x}               -> set one cup's starting reading by hand
       {cup: n, clear: true}          -> forget one cup's starting reading"""
    data = request.get_json(silent=True) or {}
    b = load_baseline()
    now_s = datetime.now().isoformat(timespec="seconds")
    if "raw" in data or data.get("clear"):
        cup = cup_arg(data)
        if cup is None:
            return jsonify(error="bad cup"), 400
        if data.get("clear"):
            b.pop(cup, None)
        else:
            try:
                raw = float(data["raw"])
            except (TypeError, ValueError):
                return jsonify(error="raw must be a number"), 400
            if not 0 < raw < 1023:
                return jsonify(error="raw must be between 0 and 1023"), 400
            b[cup] = {"raw": round(raw, 1), "time": now_s, "how": "typed in"}
        save_baseline(b)
        return jsonify(ok=True, baseline={str(k): v for k, v in b.items()})

    cups = data.get("cups") or list(range(1, NUM_CUPS + 1))
    overwrite = bool(data.get("overwrite"))
    done, skipped, problems = [], [], []
    t = time.time()
    with state_lock:
        recent = {c: [r for ts, r in live_raw.get(c, []) if t - ts <= 20] for c in range(1, NUM_CUPS + 1)}
    for c in cups:
        try:
            c = int(c)
        except (TypeError, ValueError):
            continue
        if not 1 <= c <= NUM_CUPS:
            continue
        if c in b and not overwrite:
            skipped.append(c); continue
        vals = recent.get(c, [])
        if len(vals) < 5:
            problems.append(f"cup {c}: no readings - board connected?"); continue
        avg = sum(vals) / len(vals)
        sd = (sum((v - avg) ** 2 for v in vals) / len(vals)) ** 0.5
        if not FAULT_LOW <= avg <= FAULT_HIGH:
            problems.append(f"cup {c}: raw {avg:.0f} is not a working sensor - check it"); continue
        if sd > 10:
            problems.append(f"cup {c}: reading still moving (+/-{sd:.0f}) - try again"); continue
        b[c] = {"raw": round(avg, 1), "sd": round(sd, 1), "n": len(vals), "time": now_s,
                "how": "recorded (20 s average)"}
        done.append(c)
    save_baseline(b)
    print(f"[baseline] recorded {done} skipped {skipped} problems {problems}", flush=True)
    return jsonify(ok=True, recorded=done, skipped=skipped, problems=problems,
                   baseline={str(k): v for k, v in b.items()})


@app.route("/api/capture")
def capture():
    """Average of one cup's raw readings since `since` (server time). Call without
    `since` to get the server clock, wait while readings accumulate, then call again."""
    cup = cup_arg(request.args)
    if cup is None:
        return jsonify(error="bad cup"), 400
    now = time.time()
    try:
        since = float(request.args["since"])
    except (KeyError, ValueError):
        return jsonify(now=now)
    with state_lock:
        vals = [r for t, r in live_raw.get(cup, []) if t >= since]
    if not vals:
        return jsonify(now=now, n=0)
    avg = sum(vals) / len(vals)
    sd = (sum((v - avg) ** 2 for v in vals) / len(vals)) ** 0.5
    return jsonify(now=now, n=len(vals), avg=round(avg, 1), sd=round(sd, 1))


@app.route("/api/hold", methods=["POST"])
def set_hold():
    """Pause (or resume) watering on every cup. Stored on the boards, no time limit."""
    on = bool((request.get_json(silent=True) or {}).get("on"))
    # remember the choice first: board_keeper() applies it to any board that misses it
    # (unplugged, rebooting, or not confirming right now)
    set_desired_hold(on)
    ports = list(open_ports)
    if not ports:
        return jsonify(error="no Arduinos connected - your choice is saved and will be "
                             "applied when they reconnect"), 503
    with state_lock:
        for p in ports:
            hold.pop(p, None)
    send_command(f"HOLDALL,{1 if on else 0}")
    for _ in range(40):                      # each board logs 6 rows first, allow 4 s
        time.sleep(0.1)
        with state_lock:
            done = all(hold.get(p) == on for p in ports)
        if done:
            break
    if not done:
        return jsonify(error="a board did not confirm yet - your choice is saved and will "
                             "be re-sent to it every 15 s"), 504
    print(f"[hold] all watering {'PAUSED' if on else 'RESUMED'}", flush=True)
    return jsonify(ok=True, hold=on)


MAX_MANUAL_S = 0.5    # must match MAX_MANUAL_MS in the sketch (which also hard-caps every pump)


@app.route("/api/run", methods=["POST"])
def run_pump():
    """Run one pump now for `seconds` (0 = stop). Ignores pause / monitor-only."""
    data = request.get_json(silent=True) or {}
    cup = cup_arg(data)
    if cup is None:
        return jsonify(error="bad cup"), 400
    try:
        secs = float(data.get("seconds", 0))
    except (TypeError, ValueError):
        return jsonify(error="seconds must be a number"), 400
    secs = max(0.0, min(secs, MAX_MANUAL_S))
    want = "MANUAL_ON" if secs > 0 else "MANUAL_OFF"
    sent = time.time()
    send_command(f"RUN,{cup},{int(secs * 1000)}")
    for _ in range(30):                      # wait up to 3 s for the board's log row
        time.sleep(0.1)
        with state_lock:
            ev = manual_ev.get(cup)
        if ev and ev[0] >= sent and ev[1] == want:
            break
    else:
        if secs == 0:                        # nothing was running - nothing to stop
            return jsonify(ok=True, seconds=0)
        return jsonify(error="board did not confirm - is it plugged in?"), 504
    print(f"[manual] cup {cup}: {'run ' + format(secs, 'g') + ' s' if secs else 'stop'}", flush=True)
    return jsonify(ok=True, seconds=secs)


@app.route("/api/pulse", methods=["POST"])
def set_pulse():
    """Automatic pulse length for every cup, in ms (saved on each board)."""
    try:
        ms = int(round(float((request.get_json(silent=True) or {}).get("ms"))))
    except (TypeError, ValueError):
        return jsonify(error="ms must be a number"), 400
    ms = max(200, min(ms, 500))               # same limits the firmware enforces
    ports = list(open_ports)
    if not ports:
        return jsonify(error="no Arduinos connected"), 503
    with state_lock:
        for p in ports:
            pulse_ms.pop(p, None)
    send_command(f"SETPULSE,{ms}")
    for _ in range(30):
        time.sleep(0.1)
        with state_lock:
            done = all(pulse_ms.get(p) == ms for p in ports)
        if done:
            break
    if not done:
        return jsonify(error="a board did not confirm - check the USB cables"), 504
    print(f"[pulse] automatic pulse set to {ms} ms", flush=True)
    return jsonify(ok=True, ms=ms)


@app.route("/api/arm", methods=["POST"])
def arm():
    """Turn automatic watering on/off for one cup (stored on the board)."""
    data = request.get_json(silent=True) or {}
    cup = cup_arg(data)
    if cup is None:
        return jsonify(error="bad cup"), 400
    on = bool(data.get("on"))
    with state_lock:
        calib.pop(cup, None)
    send_command(f"ARM,{cup},{1 if on else 0}")
    for _ in range(30):
        time.sleep(0.1)
        with state_lock:
            got = calib.get(cup)
        if got:
            break
    if not got or got[2] != on:
        return jsonify(error="board did not confirm - is it plugged in?"), 504
    set_desired_armed(cup, on)
    print(f"[arm] cup {cup}: automatic watering {'ON' if on else 'OFF'}", flush=True)
    return jsonify(ok=True, armed=on)


@app.route("/api/pause", methods=["POST"])
def pause():
    data = request.get_json(silent=True) or {}
    cup = cup_arg(data)
    if cup is None:
        return jsonify(error="bad cup"), 400
    on = bool(data.get("on"))
    send_command(f"PAUSE,{cup},{1 if on else 0}")
    return jsonify(ok=True)


@app.route("/api/cal", methods=["POST"])
def set_cal():
    """Two-point calibration in the cup's own soil: sensor raw + soil-tester % taken
    before watering (1) and after (2). The line through them is converted to the
    raw values it predicts for 0% and 100%, which is what the firmware stores."""
    data = request.get_json(silent=True) or {}
    cup = cup_arg(data)
    try:
        r1, p1 = float(data.get("raw1")), float(data.get("pct1"))
        r2, p2 = float(data.get("raw2")), float(data.get("pct2"))
    except (TypeError, ValueError):
        return jsonify(error="fill in both sensor readings and both tester readings"), 400
    if cup is None:
        return jsonify(error="bad cup"), 400
    if not (0 <= p1 <= 100 and 0 <= p2 <= 100):
        return jsonify(error="tester readings must be 0-100 %"), 400
    if p2 - p1 < 5:
        return jsonify(error="the after-watering tester reading must be at least "
                             "5 points higher than before"), 400
    if r1 - r2 < 15:
        return jsonify(error="the sensor barely moved between readings (it should read "
                             "lower after watering) - let the water soak in and recapture"), 400

    slope = (p2 - p1) / (r1 - r2)          # % per raw count
    dry = r1 + p1 / slope                  # raw at 0 %
    wet = dry - 100 / slope                # raw at 100 %
    if not (0 <= wet < dry <= 1023):
        return jsonify(error=f"these points give 0% = {dry:.0f} and 100% = {wet:.0f} raw, "
                             "outside what the sensor can read - recheck the numbers"), 400

    with state_lock:
        calib.pop(cup, None)
    send_command(f"CAL,{cup},{dry:.1f},{wet:.1f}")
    for _ in range(30):                      # wait up to 3 s for the board to confirm
        time.sleep(0.1)
        with state_lock:
            got = calib.get(cup)
        if got:
            break
    if not got or abs(got[0] - dry) > 0.2 or abs(got[1] - wet) > 0.2:
        return jsonify(error="board did not confirm - is it plugged in?"), 504

    new = not os.path.exists(CAL_LOG)
    with write_lock, open(CAL_LOG, "a", newline="") as f:
        if new:
            f.write("timestamp,cup,raw_before,tester_before_pct,raw_after,tester_after_pct,"
                    "raw_at_0pct,raw_at_100pct\n")
        f.write(f"{datetime.now().isoformat(timespec='seconds')},{cup},{r1:.1f},{p1:g},"
                f"{r2:.1f},{p2:g},{dry:.1f},{wet:.1f}\n")
    set_desired_armed(cup, True)             # saving a calibration switches the cup on
    print(f"[cal] cup {cup}: {r1:.1f}->{p1:g}%, {r2:.1f}->{p2:g}% "
          f"=> 0% at {dry:.1f}, 100% at {wet:.1f}", flush=True)
    return jsonify(ok=True, dry=got[0], wet=got[1])


@app.route("/api/status")
def status():
    names = load_names()
    with recent_lock:
        latest = dict(latest_row)
        hist = {c: list(d) for c, d in hist_pts.items()}
        evs = list(recent_ev)
        soaking = set(soaking_set)
    events = []
    cutoff = datetime.now() - timedelta(hours=HISTORY_H)

    for ts, c, e in evs:
        if ts >= cutoff:
            ev = {"time": ts.strftime("%m/%d %H:%M"),
                  "cup": c, "name": names.get(c, ""), "event": e}
            if ev["event"] in ("HOLD_ON", "HOLD_OFF"):
                # one row per cup on the board - show it once per minute as "all cups"
                ev.update(cup="all", name="")
                if events and events[-1]["event"] == ev["event"] and events[-1]["time"] == ev["time"]:
                    continue
            events.append(ev)

    now = datetime.now()
    with state_lock:
        held = set(paused)
        monitor = {c for c, v in calib.items() if not v[2]}
        hold_now = any(hold.values())
        if hold_now:   # "pause watering" = every cup on that board is monitor-only
            monitor |= {c for p, on in hold.items() if on for c in port_cups[p]}
        used = dict(used_ms)
        for c, v in pc_used.items():             # show the higher of the board's and the PC's count
            if pc_day == now.date() and v > used.get(c, 0):
                used[c] = v
        capped = {c for c in range(1, NUM_CUPS + 1) if pc_capped(c)}
    chosen_on = {c for c, v in load_desired_armed().items() if v}
    cups = []
    for c in range(1, NUM_CUPS + 1):
        r = latest.get(c)
        if not r:
            cups.append({"cup": c, "name": names.get(c, ""), "state": "nodata",
                         "pct": None, "pump": False, "age": None, "history": []})
            continue
        age = (now - r["_ts"]).total_seconds() / 60
        try:
            bad = not (FAULT_LOW <= float(r.get("raw")) <= FAULT_HIGH)
        except (TypeError, ValueError):
            bad = True
        if age > STALE_MIN:           state = "stale"
        elif r["_pump"]:              state = "watering"   # incl. manual runs while paused
        elif bad:                     state = "fault"
        elif c in held:               state = "paused"
        elif c in capped and c in chosen_on and not hold_now: state = "limit"
        elif c in monitor:            state = "monitor"
        elif used.get(c, 0) >= DAILY_S * 1000 - 50: state = "limit"
        elif c in soaking:            state = "soaking"
        elif r["_pct"] < START_BELOW: state = "dry"
        else:                         state = "ok"
        cups.append({"cup": c, "name": names.get(c, ""), "state": state,
                     "pct": round(r["_pct"], 1),
                     "raw": r.get("raw"), "pump": r["_pump"],
                     "used_s": round(used[c] / 1000, 1) if c in used else None,
                     "age": round(age, 1), "history": hist.get(c, [])[::2]})

    return jsonify({"cups": cups, "events": events[-25:][::-1],
                    "daily_s": DAILY_S,
                    "boards": sorted(open_ports), "hold": hold_now,
                    "pulse_ms": sorted(set(pulse_ms.values())),
                    "start_below": START_BELOW, "stop_at": STOP_AT,
                    "updated": now.strftime("%b %d, %Y  %H:%M:%S")})


PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>L.A.N.O.S. Irrigation</title>
<style>
  :root{--bg:#11161c;--card:#1a222b;--line:#2b3641;--text:#e6edf3;--dim:#8b9aa8;
        --ok:#3fb950;--dry:#d29922;--water:#2f81f7;--bad:#f85149}
  *{box-sizing:border-box}
  body{margin:0;padding:20px;background:var(--bg);color:var(--text);
       font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
  header{display:flex;flex-wrap:wrap;gap:12px;align-items:baseline;
         justify-content:space-between;margin-bottom:18px}
  h1{font-size:19px;margin:0;letter-spacing:.3px}
  .sub{color:var(--dim);font-size:13px}
  .sub a{color:var(--dim)}
  .grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(220px,1fr))}
  .cup{background:var(--card);border:1px solid var(--line);border-left-width:4px;
       border-radius:8px;padding:12px 14px}
  .cup.ok{border-left-color:var(--ok)} .cup.dry{border-left-color:var(--dry)}
  .cup.watering,.cup.soaking{border-left-color:var(--water)}
  .cup.stale,.cup.nodata{border-left-color:var(--bad);opacity:.75}
  .cup.fault{border-left-color:var(--bad)}
  .cup.fault .pct{color:var(--dim);text-decoration:line-through}
  .top{display:flex;justify-content:space-between;align-items:baseline}
  .name{font-size:13px;color:var(--dim);text-transform:uppercase;letter-spacing:.5px}
  .pct{font-size:28px;font-weight:600;font-variant-numeric:tabular-nums}
  .tag{font-size:11px;padding:2px 7px;border-radius:99px;border:1px solid var(--line);
       color:var(--dim);text-transform:uppercase;letter-spacing:.5px}
  .tag.watering,.tag.soaking{color:var(--water);border-color:var(--water)}
  .tag.dry{color:var(--dry);border-color:var(--dry)}
  .tag.stale,.tag.nodata,.tag.fault{color:var(--bad);border-color:var(--bad)}
  .ev .SENSOR_FAULT{color:var(--bad)} .ev .SENSOR_OK{color:var(--ok)}
  svg.spark{width:100%;height:46px;margin-top:8px;display:block}
  .meta{font-size:11px;color:var(--dim);margin-top:4px}
  .events{margin-top:24px;background:var(--card);border:1px solid var(--line);
          border-radius:8px;padding:14px 16px}
  .events h2{font-size:13px;margin:0 0 10px;color:var(--dim);
             text-transform:uppercase;letter-spacing:.5px}
  .ev{display:flex;gap:12px;font-size:13px;padding:3px 0;font-variant-numeric:tabular-nums}
  .ev span:first-child{color:var(--dim);min-width:105px}
  .ev span:nth-child(2){min-width:54px}
  .ev .SAFETY_CUTOFF,.ev .DAILY_LIMIT{color:var(--bad)} .ev .PUMP_ON{color:var(--water)}
  .cup.limit{border-left-color:var(--bad)} .tag.limit{color:var(--bad);border-color:var(--bad)}
  .used.high{color:var(--dry)} .used.full{color:var(--bad);font-weight:600}
  .ev .PUMP_OFF,.ev .CYCLE_DONE{color:var(--ok)} .ev .PAUSED,.ev .RESUMED{color:var(--dim)}
  .cup.paused,.cup.monitor{border-left-color:var(--dim)}
  .tag.paused{color:var(--text);border-color:var(--dim)}
  .label{font-size:15px;font-weight:600;margin-top:2px;white-space:nowrap;
         overflow:hidden;text-overflow:ellipsis}
  .gear{background:none;border:0;color:var(--dim);cursor:pointer;font-size:15px;
        padding:0 0 0 6px;line-height:1}
  .gear:hover{color:var(--text)}
  dialog{background:var(--card);color:var(--text);border:1px solid var(--line);
         border-radius:10px;padding:18px 20px;width:min(430px,calc(100vw - 32px))}
  dialog::backdrop{background:#0009}
  dialog h2{font-size:16px;margin:0 0 14px}
  dialog h3{font-size:12px;color:var(--dim);text-transform:uppercase;letter-spacing:.5px;
            margin:18px 0 8px}
  dialog input{background:var(--bg);color:var(--text);border:1px solid var(--line);
               border-radius:6px;padding:8px 10px;font:inherit}
  dialog input[type=number]{width:90px}
  .row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .row input[type=text]{flex:1;min-width:0}
  .btn{background:var(--line);color:var(--text);border:0;border-radius:6px;
       padding:8px 12px;font:inherit;font-size:14px;cursor:pointer}
  .btn.primary{background:var(--water);color:#fff;font-weight:600}
  .btn:disabled{opacity:.45;cursor:default}
  .livebox{background:var(--bg);border:1px solid var(--line);border-radius:6px;
           padding:10px 12px;font-variant-numeric:tabular-nums;font-size:14px}
  .livebox b{font-size:20px}
  .hint{font-size:12px;color:var(--dim);margin:6px 0 0}
  ol.steps{padding-left:20px;margin:10px 0}
  ol.steps li{margin-bottom:12px;font-size:14px}
  ol.steps .row{margin-top:6px}
  .msg{font-size:13px;margin-top:10px;min-height:1em}
  .msg.err{color:var(--bad)} .msg.good{color:var(--ok)}
  .foot{display:flex;justify-content:flex-end;margin-top:16px}
  html{-webkit-text-size-adjust:100%}
  .cup{cursor:pointer}
  .mid{display:flex;justify-content:space-between;align-items:center;gap:6px}
  .banner{background:#f8514922;border:1px solid var(--bad);color:var(--text);
          border-radius:8px;padding:10px 14px;margin-bottom:14px;font-size:14px}
  dialog{max-height:calc(100dvh - 24px);overflow:auto}
  dialog input{font-size:16px}          /* below 16px iPhone Safari zooms on focus */
  .preview{background:var(--bg);border-radius:6px;padding:8px 10px;margin-top:4px}
  .hdr-right{display:flex;flex-direction:column;align-items:flex-end;gap:6px}
  .basetbl{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
  .basetbl th{text-align:left;font-size:11px;color:var(--dim);font-weight:500;padding:4px 6px}
  .basetbl td{padding:6px;border-top:1px solid var(--line);vertical-align:middle}
  .basetbl .when{display:block;font-size:11px;color:var(--dim)}
  .basetbl .btn{padding:5px 9px;font-size:12px}
  #baseDlg{width:min(520px,calc(100vw - 32px))}
  .acts{display:flex;align-items:center;gap:2px}
  .water{background:#2f81f722;color:#58a6ff;border:1px solid var(--water);border-radius:99px;
         font:inherit;font-size:12px;font-weight:600;padding:3px 9px;cursor:pointer;white-space:nowrap}
  .water.on{background:var(--water);color:#fff}
  .water:disabled{opacity:.4;cursor:default}
  @media (max-width:560px){ .water{font-size:11px;padding:4px 8px} }
  .btn.hold{background:var(--dry);color:#11161c;font-weight:600}
  .btn.hold.resume{background:var(--ok)}
  .holdban{background:#d2992222;border-color:var(--dry)}
  @media (max-width:560px){
    header{flex-direction:column;align-items:stretch}
    .hdr-right{flex-direction:column-reverse;align-items:stretch}
    .btn.hold{width:100%;padding:12px}
  }
  @media (max-width:560px){
    body{padding:12px}
    header{margin-bottom:12px;gap:4px}
    h1{font-size:17px}
    .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
    .cup{padding:9px 10px 8px;border-left-width:3px}
    .name{font-size:11px}
    .label{font-size:13px}
    .pct{font-size:22px}
    .tag{font-size:9.5px;padding:1px 6px}
    svg.spark{height:30px;margin-top:4px}
    .gear{font-size:17px;padding:2px 0 2px 8px}
    .events{margin-top:14px;padding:12px}
    .ev{flex-wrap:wrap;gap:2px 10px;padding:5px 0;border-bottom:1px solid var(--line)}
    .ev:last-child{border-bottom:0}
    .ev span:first-child{min-width:0}
    dialog{padding:16px}
    .btn{padding:10px 12px}
  }
</style></head><body>
<header><div><h1>L.A.N.O.S. Irrigation</h1><div class="sub" id="band"></div></div>
<div class="hdr-right"><button class="btn hold" id="holdBtn" disabled>⏸ Pause watering</button>
<div class="sub">Automatic pulse: <a href="#" id="pulseLink">—</a> · then 30 s soak</div>
<div class="sub"><a href="#" id="baseLink">Starting readings for calibration</a></div>
<div class="sub"><span id="updated">connecting…</span> · <a href="/logout">lock</a></div></div></header>
<div class="banner" id="banner" hidden></div>
<div class="banner holdban" id="holdBanner" hidden>⏸ Watering paused — all cups are monitor only.
  Sensors are still read and logged; no pump runs until you press Resume watering.</div>
<div class="grid" id="grid"></div>
<div class="events"><h2>Recent events</h2><div id="events"></div></div>

<dialog id="dlg">
  <h2 id="dTitle">Cup</h2>
  <h3>Name</h3>
  <div class="row"><input type="text" id="dName" maxlength="40" placeholder="e.g. Blend A - radish 1">
    <button class="btn" id="dNameSave">Save</button></div>
  <div class="msg" id="dNameMsg"></div>

  <h3>Automatic watering</h3>
  <div class="row"><span id="armState" style="flex:1">—</span>
    <button class="btn" id="armBtn" disabled>…</button></div>
  <p class="hint">Off = monitor only, the pump never runs. Saving a calibration turns it on.</p>
  <div class="msg" id="armMsg"></div>

  <h3>Run pump manually</h3>
  <div class="row"><input type="number" id="runSecs" min="0.2" max="0.5" step="0.05" value="0.2"
      inputmode="decimal"> seconds
    <button class="btn primary" id="runBtn">Run pump</button>
    <button class="btn" id="stopBtn" hidden>Stop</button></div>
  <p class="hint">0.2–0.5 s (below 0.2 s some pumps don't push any water; no pump ever runs longer
    than 0.5 s — both enforced on the board). Works even when watering is paused or the
    cup is monitor only. The 💧 button on the card uses the last value run here.</p>
  <div class="msg" id="runMsg"></div>

  <h3>Calibration</h3>
  <div class="livebox">Sensor now <b id="dRaw">—</b> <span id="dSpread" class="hint"></span><br>
    <span class="hint" id="dCal">saved: —</span>
    <div class="hint" id="dSrc"></div></div>
  <div id="calIdle">
    <p class="hint">Two readings in this cup's own soil, each checked with the soil tester:
      one before watering, one after. The pump is held off while this is open.</p>
    <div class="row" style="margin-top:10px"><button class="btn primary" id="calStart">Start calibration</button></div>
  </div>
  <div id="calRun" hidden>
    <ol class="steps">
      <li><b>Before watering.</b> <span id="baseNote">Leave the sensor in the soil. Capture the
        sensor, and measure the soil right next to it with the tester.</span>
        <div class="row"><button class="btn" id="cap1">Capture sensor</button>
          <input type="number" id="raw1" step="0.1" inputmode="decimal" placeholder="sensor"></div>
        <div class="row">Tester <input type="number" id="pct1" step="0.1" inputmode="decimal" placeholder="%"> %</div></li>
      <li><b>Add water</b> and let it soak in, until the sensor number stops dropping.
        Then capture and test again.
        <div class="row"><button class="btn" id="cap2">Capture sensor</button>
          <input type="number" id="raw2" step="0.1" inputmode="decimal" placeholder="sensor"></div>
        <div class="row">Tester <input type="number" id="pct2" step="0.1" inputmode="decimal" placeholder="%"> %</div></li>
      <li><div class="hint preview" id="calPreview">Fill in both steps to preview.</div>
        <div class="row" style="margin-top:8px"><button class="btn primary" id="calSave">Save to board</button>
          <button class="btn" id="calCancel">Cancel</button></div></li>
    </ol>
  </div>
  <div class="msg" id="calMsg"></div>
  <div class="foot"><button class="btn" id="dClose">Close</button></div>
</dialog>

<dialog id="baseDlg">
  <h2>Starting readings</h2>
  <p class="hint">Each cup's sensor value before watering (average of the last 20 s). When you
    calibrate a cup, this fills in its "before watering" reading - you only enter the tester %.
    Do this with the soil settled and before any watering.</p>
  <div class="row" style="margin:10px 0">
    <button class="btn primary" id="baseAll">Record all cups without one</button></div>
  <table class="basetbl"><thead><tr><th>Cup</th><th>Now</th><th>Starting reading</th><th></th></tr></thead>
    <tbody id="baseRows"></tbody></table>
  <div class="msg" id="baseMsg"></div>
  <div class="foot"><button class="btn" id="baseClose">Close</button></div>
</dialog>
<script>
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const $ = id => document.getElementById(id);
let names = {};
async function post(url, body){
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({error: 'HTTP ' + r.status}));
  if(!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
function spark(h, lo, hi){
  if(h.length < 2) return '';
  const W=200,H=46,vals=h.map(p=>p[1]);
  const min=Math.min(...vals,lo)-5, max=Math.max(...vals,hi)+5, span=(max-min)||1;
  const y=v=>H-((v-min)/span)*H;
  const d=vals.map((v,i)=>`${i?'L':'M'}${(i/(vals.length-1))*W},${y(v).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <line x1="0" x2="${W}" y1="${y(lo)}" y2="${y(lo)}" stroke="#d29922" stroke-width="1"
          stroke-dasharray="3 3" opacity=".6"/>
    <line x1="0" x2="${W}" y1="${y(hi)}" y2="${y(hi)}" stroke="#3fb950" stroke-width="1"
          stroke-dasharray="3 3" opacity=".6"/>
    <path d="${d}" fill="none" stroke="#58a6ff" stroke-width="1.8"
          vector-effect="non-scaling-stroke"/></svg>`;
}
const LABEL={ok:'ok',dry:'dry',watering:'watering',paused:'calibrating',monitor:'monitor only',
             fault:'sensor fault', soaking:'soaking', limit:'daily limit',
             stale:'no signal',nodata:'no data'};
async function tick(){
  try{
    const res = await fetch('/api/status');
    if(res.redirected || res.status===302){ location.reload(); return; }
    const d = await res.json();
    document.getElementById('updated').textContent = 'Updated ' + d.updated;
    document.getElementById('band').textContent =
      `Waters below ${d.start_below}% · target ${d.stop_at}%`;
    const nb = d.boards.length;
    $('banner').hidden = nb >= 2;
    $('banner').textContent = nb === 0
      ? '⚠ No Arduinos connected to the laptop — check the USB cables. Readings below are old.'
      : `⚠ Only one Arduino connected (${d.boards[0]}) — check the other USB cable.`;
    holdOn = d.hold;
    pulseNow = d.pulse_ms.length === 1 ? d.pulse_ms[0] : null;
    $('pulseLink').textContent = !d.pulse_ms.length ? '—'
      : d.pulse_ms.length > 1 ? 'boards differ (' + d.pulse_ms.map(m => m/1000 + ' s').join(' / ') + ') — set it'
      : (pulseNow/1000) + ' s';
    $('holdBanner').hidden = !d.hold;
    if(!holdBusy){
      $('holdBtn').disabled = nb === 0;
      $('holdBtn').textContent = d.hold ? '▶ Resume watering' : '⏸ Pause watering';
      $('holdBtn').classList.toggle('resume', d.hold);
    }
    d.cups.forEach(c => names[c.cup] = c.name);
    document.getElementById('grid').innerHTML = d.cups.map(c=>`
      <div class="cup ${c.state}" onclick="openCup(${c.cup})">
        <div class="top"><span class="name">Cup ${c.cup}</span>
          <span class="acts">${waterBtn(c.cup, d.boards.length > 0)}<button class="gear"
            title="Name, calibrate, settings">⚙</button></span></div>
        ${c.name ? `<div class="label" title="${esc(c.name)}">${esc(c.name)}</div>` : ''}
        <div class="mid"><span class="pct">${c.pct===null?'—':c.pct+'%'}</span>
          <span class="tag ${c.state}">${LABEL[c.state]}</span></div>
        ${spark(c.history, d.start_below, d.stop_at)}
        <div class="meta">${c.state==='fault' ? `raw ${c.raw} — check this sensor's wiring` : c.age===null?'never reported':
          c.age<1?'live':'last seen '+c.age+' min ago'}${c.used_s===null ? '' :
          ` · <span class="used ${c.used_s >= d.daily_s ? 'full' : c.used_s >= d.daily_s*0.6 ? 'high' : ''}"
            title="Pumping today. Automatic watering stops at ${d.daily_s} s/day.">today ${c.used_s} / ${d.daily_s} s</span>`}</div>
      </div>`).join('');
    document.getElementById('events').innerHTML = d.events.length
      ? d.events.map(e=>`<div class="ev"><span>${e.time}</span>
          <span>${e.cup==='all'?'All cups':'Cup '+e.cup}${e.name?' · '+esc(e.name):''}</span><span class="${e.event}">${e.event}</span></div>`).join('')
      : '<div class="ev"><span>No events yet</span></div>';
  }catch(e){ document.getElementById('updated').textContent = 'Connection lost — retrying'; }
}
tick(); setInterval(tick, 5000);

// ---- starting ("before watering") readings for calibration, all cups at once
let baseline = {}, baseTimer = null;
async function loadBaseline(){
  try{ baseline = await (await fetch('/api/baseline')).json(); }catch(e){}
  return baseline;
}
async function drawBaseline(){
  let live = {};
  try{ live = await (await fetch('/api/live')).json(); }catch(e){}
  $('baseRows').innerHTML = Array.from({length:12}, (_, k) => k + 1).map(c => {
    const L = live[c] || {}, B = baseline[c];
    const now = L.raw == null ? '—' : L.raw.toFixed(1);
    const nm = names[c] ? ' <span class="when">' + esc(names[c]) + '</span>' : '';
    const b = B ? `<b>${B.raw}</b><span class="when">${esc(B.how)} ${esc(B.time.replace('T',' ').slice(5,16))}</span>`
                : '<span class="when">none yet</span>';
    return `<tr><td>${c}${nm}</td><td>${now}</td><td>${b}</td><td style="white-space:nowrap">
      <button class="btn" onclick="baseRecord(${c})">${B ? 'Re-record' : 'Record'}</button>
      <button class="btn" onclick="baseType(${c})">Type</button></td></tr>`;
  }).join('');
}
function baseShow(j){
  baseline = j.baseline || baseline;
  const parts = [];
  if(j.recorded && j.recorded.length) parts.push('Recorded cups ' + j.recorded.join(', ') + '.');
  if(j.skipped && j.skipped.length) parts.push('Kept existing readings for cups ' + j.skipped.join(', ') + '.');
  if(j.problems && j.problems.length) parts.push(j.problems.join('; ') + '.');
  setMsg('baseMsg', parts.join(' '), j.problems && j.problems.length ? 'err' : 'good');
  drawBaseline();
}
async function baseRecord(c){
  if(baseline[c] && !confirm('Replace cup ' + c + ' starting reading (' + baseline[c].raw + ') with its current value?')) return;
  try{ baseShow(await post('/api/baseline', {cups:[c], overwrite:true})); }
  catch(e){ setMsg('baseMsg', e.message, 'err'); }
}
async function baseType(c){
  const v = prompt('Starting sensor reading for cup ' + c + ' (raw, e.g. 455.2). Leave empty to clear it.',
                   baseline[c] ? baseline[c].raw : '');
  if(v === null) return;
  try{ baseShow(v.trim() === '' ? await post('/api/baseline', {cup:c, clear:true})
                                : await post('/api/baseline', {cup:c, raw:parseFloat(v)})); }
  catch(e){ setMsg('baseMsg', e.message, 'err'); }
}
$('baseAll').onclick = async () => {
  try{ baseShow(await post('/api/baseline', {overwrite:false})); }
  catch(e){ setMsg('baseMsg', e.message, 'err'); }
};
$('baseLink').onclick = async e => {
  e.preventDefault();
  setMsg('baseMsg');
  await loadBaseline(); await drawBaseline();
  $('baseDlg').showModal();
  baseTimer = setInterval(drawBaseline, 2000);
};
$('baseClose').onclick = () => $('baseDlg').close();
$('baseDlg').addEventListener('close', () => clearInterval(baseTimer));
loadBaseline();

// ---- 💧 Water button on each card: manual run, ignores pause / monitor-only
const runningUntil = {};                   // cup -> ms timestamp the manual run ends
// v3 key: phones remember older defaults (3 s, then 0.5 s) under earlier keys - ignore them
function lastSecs(){ try{ return Math.min(0.5, Math.max(0.2, parseFloat(localStorage.getItem('lanosRunSecs3')) || 0.2)); }catch(e){ return 0.2; } }
function saveSecs(s){ try{ localStorage.setItem('lanosRunSecs3', s); }catch(e){} }
function waterBtn(cup, online){
  const left = (runningUntil[cup] || 0) - Date.now();
  if(left > 0) return `<button class="water on" onclick="event.stopPropagation();quickRun(${cup})">■ Stop ${Math.ceil(left/1000)}s</button>`;
  return `<button class="water" ${online?'':'disabled'} title="Run this pump ${lastSecs()} s"
    onclick="event.stopPropagation();quickRun(${cup})">💧 Water</button>`;
}
async function quickRun(cup){
  const stopping = (runningUntil[cup] || 0) > Date.now();
  const secs = stopping ? 0 : lastSecs();
  try{ await post('/api/run', {cup, seconds:secs}); }
  catch(e){ alert(`Cup ${cup}: could not ${stopping?'stop':'start'} the pump - ${e.message}`); return; }
  if(stopping){ delete runningUntil[cup]; }
  else{
    runningUntil[cup] = Date.now() + secs*1000;
    setTimeout(() => { delete runningUntil[cup]; tick(); }, secs*1000 + 300);
  }
  tick();
}
setInterval(() => { if(Object.keys(runningUntil).length) tick(); }, 1000);

let pulseNow = null;
$('pulseLink').onclick = async e => {
  e.preventDefault();
  // (this page lives in a Python string: no backslash escapes in here)
  const v = prompt('Automatic pulse length in seconds (0.2 to 0.5). ' +
    'Tip: first find the shortest that reliably pushes water using a cup Water button.',
    pulseNow ? pulseNow/1000 : '0.2');
  if(v === null) return;
  const s = parseFloat(v);
  if(isNaN(s)){ alert('Not a number'); return; }
  try{ const j = await post('/api/pulse', {ms: Math.round(s*1000)});
       alert('Automatic pulse set to ' + j.ms/1000 + ' s on both boards.'); }
  catch(err){ alert('Could not set the pulse: ' + err.message); }
  tick();
};

let holdOn = false, holdBusy = false;
$('holdBtn').onclick = async () => {
  const on = !holdOn;
  holdBusy = true; $('holdBtn').disabled = true;
  $('holdBtn').textContent = on ? 'Pausing…' : 'Resuming…';
  try{ await post('/api/hold', {on}); }
  catch(e){ alert('Could not ' + (on?'pause':'resume') + ' watering: ' + e.message); }
  holdBusy = false; tick();
};

// ---- per-cup dialog: name + calibration
let cur = null, calibrating = false, liveTimer = null, lastLive = null, keepTimer = null;
const CAL_FIELDS = ['raw1','pct1','raw2','pct2'];
const CAPTURE_S = 20;

function setMsg(id, text, kind){ const m=$(id); m.textContent=text||''; m.className='msg '+(kind||''); }
function showCal(on){
  calibrating=on; $('calIdle').hidden=on; $('calRun').hidden=!on;
  clearInterval(keepTimer);
  // re-send the pause every 4 min so a long soak doesn't hit the board's 10-min auto-resume
  if(on) keepTimer = setInterval(() => post('/api/pause', {cup:cur, on:true}).catch(()=>{}), 240000);
}

function openCup(cup){
  if($('dlg').open) return;
  cur = cup;
  $('dTitle').textContent = 'Cup ' + cup + (names[cup] ? ' · ' + names[cup] : '');
  $('dName').value = names[cup] || '';
  CAL_FIELDS.forEach(f => $(f).value = '');
  const B = baseline[cup];
  if(B){                                   // starting reading already recorded for this cup
    $('raw1').value = B.raw;
    $('baseNote').textContent = 'Sensor reading filled in from the starting reading (' +
      B.how + ' ' + B.time.replace('T',' ').slice(5,16) + '). Just enter the tester % you measured then.';
  }else{
    $('baseNote').textContent = 'Leave the sensor in the soil. Capture the sensor, and measure ' +
      'the soil right next to it with the tester.';
  }
  preview();
  setMsg('dNameMsg'); setMsg('calMsg'); setMsg('armMsg');
  if(runTimer) runDone(''); else setMsg('runMsg');
  $('runSecs').value = lastSecs();
  showCal(false);
  $('dlg').showModal();
  pollLive(); liveTimer = setInterval(pollLive, 1000);
}

async function pollLive(){
  try{
    const r = await fetch('/api/live');
    if(r.redirected){ location.reload(); return; }
    const all = await r.json(); lastLive = all[cur];
  }catch(e){ return; }
  const L = lastLive;
  $('dRaw').textContent = L.raw===null ? '—' : L.raw.toFixed(1);
  $('dSpread').textContent = L.spread===null ? 'no readings — board unplugged?'
    : (L.spread <= 4 ? 'steady' : 'jumping ' + L.spread + ' in 10 s');
  $('dCal').textContent = L.cal ? `saved: 0% = raw ${L.cal[0]} · 100% = raw ${L.cal[1]}`
                                : 'saved: waiting for board';
  $('dSrc').innerHTML = L.src
    ? `calibrated ${esc(L.src.time)} from:<br>&nbsp;before watering: raw ${L.src.raw1} @ ${L.src.pct1}% tester` +
      `<br>&nbsp;after watering: raw ${L.src.raw2} @ ${L.src.pct2}% tester`
    : (L.cal && !L.cal[2] && L.cal[0]===591 && L.cal[1]===366 ? 'not calibrated yet (default values)'
       : L.cal ? 'no calibration record matches these values' : '');
  if(!armBusy){
    const a = L.cal ? L.cal[2] : null;
    $('armState').innerHTML = a===null ? 'waiting for board'
      : a && holdOn ? '<b style="color:var(--dry)">On, but paused</b> — "Pause watering" is on for all cups'
      : a ? '<b style="color:var(--ok)">On</b> — waters automatically'
          : '<b>Off</b> — monitor only';
    $('armBtn').disabled = a===null;
    $('armBtn').textContent = a ? 'Turn off' : 'Turn on';
    $('armBtn').dataset.on = a ? '1' : '';
  }
}

let runTimer = null;
function runDone(text, kind){
  clearInterval(runTimer); runTimer = null;
  $('runBtn').disabled = false; $('stopBtn').hidden = true;
  setMsg('runMsg', text, kind);
}
$('runBtn').onclick = async () => {
  const secs = Math.round(Math.min(0.5, Math.max(0.2, parseFloat($('runSecs').value) || 0.2)) * 100) / 100;
  $('runSecs').value = secs;
  $('runBtn').disabled = true; setMsg('runMsg', 'Starting…');
  try{ await post('/api/run', {cup:cur, seconds:secs}); }
  catch(e){ runDone(e.message, 'err'); return; }
  saveSecs(secs);
  const rc = cur; runningUntil[rc] = Date.now() + secs*1000;
  setTimeout(() => { delete runningUntil[rc]; tick(); }, secs*1000 + 300);
  $('stopBtn').hidden = false; tick();
  const end = Date.now() + secs*1000;
  runTimer = setInterval(() => {
    const left = (end - Date.now())/1000;
    if(left <= 0){ runDone(`Ran ${secs} s.`, 'good'); tick(); }
    else setMsg('runMsg', `Pumping… ${left.toFixed(1)} s left`);
  }, 100);
};
$('stopBtn').onclick = async () => {
  try{ await post('/api/run', {cup:cur, seconds:0}); delete runningUntil[cur]; runDone('Stopped.', 'good'); }
  catch(e){ setMsg('runMsg', 'Stop failed: ' + e.message, 'err'); }
  tick();
};

let armBusy = false;
$('armBtn').onclick = async () => {
  const turnOn = !$('armBtn').dataset.on;
  if(turnOn && !confirm('Turn on automatic watering for cup ' + cur +
      '? Only do this if its sensor is in the soil and calibrated.')) return;
  armBusy = true; $('armBtn').disabled = true; setMsg('armMsg', 'Sending to board…');
  try{ await post('/api/arm', {cup:cur, on:turnOn});
       setMsg('armMsg', turnOn ? 'Automatic watering on.' : 'Monitor only - pump will not run.', 'good'); }
  catch(e){ setMsg('armMsg', e.message, 'err'); }
  armBusy = false; pollLive(); tick();
};

function fitLine(){
  const [r1,p1,r2,p2] = CAL_FIELDS.map(f => parseFloat($(f).value));
  if([r1,p1,r2,p2].some(isNaN)) return null;
  if(r1 - r2 <= 0 || p2 - p1 <= 0) return {bad:true};
  const slope = (p2-p1)/(r1-r2), dry = r1 + p1/slope, wet = dry - 100/slope;
  return {dry, wet};
}
function preview(){
  const f = fitLine();
  $('calPreview').textContent = !f ? 'Fill in both steps to preview.'
    : f.bad ? 'After watering, the sensor should read lower and the tester higher than before.'
    : `This sets 0% = raw ${f.dry.toFixed(0)} and 100% = raw ${f.wet.toFixed(0)}.`
      + (lastLive && lastLive.raw!==null
          ? ` Right now that reads ${Math.max(0,Math.min(100,(f.dry-lastLive.raw)/(f.dry-f.wet)*100)).toFixed(1)}%.` : '');
}
CAL_FIELDS.forEach(f => $(f).addEventListener('input', preview));

$('dNameSave').onclick = async () => {
  try{ await post('/api/name', {cup:cur, name:$('dName').value});
       names[cur] = $('dName').value.trim(); setMsg('dNameMsg','Saved','good'); tick(); }
  catch(e){ setMsg('dNameMsg', e.message, 'err'); }
};
$('dName').onkeydown = e => { if(e.key==='Enter') $('dNameSave').click(); };

$('calStart').onclick = async () => {
  try{ await post('/api/pause', {cup:cur, on:true}); showCal(true);
       setMsg('calMsg','Pump held off for this cup.'); tick(); }
  catch(e){ setMsg('calMsg', e.message, 'err'); }
};
// Average fresh readings over CAPTURE_S seconds - the sensors are noisy, so one
// reading (or the last few from before the soil changed) isn't good enough.
async function capture(btn, field){
  const cup = cur, label = btn.textContent;
  btn.disabled = true;
  try{
    const start = await (await fetch(`/api/capture?cup=${cup}`)).json();
    for(let s = CAPTURE_S; s > 0; s--){
      btn.textContent = `Averaging… ${s}s`;
      await new Promise(r => setTimeout(r, 1000));
      if(cur !== cup || !$('dlg').open) return;
    }
    const j = await (await fetch(`/api/capture?cup=${cup}&since=${start.now}`)).json();
    if(!j.n || j.n < 5){ setMsg('calMsg', `Only ${j.n||0} readings came in - is the board plugged in?`, 'err'); return; }
    $(field).value = j.avg; preview();
    setMsg('calMsg', `Captured ${j.avg} (average of ${j.n} readings, ±${j.sd})` +
      (j.sd > 15 ? ' - very noisy, consider capturing again.' : '.'), j.sd > 15 ? 'err' : 'good');
  }catch(e){ setMsg('calMsg', 'Capture failed: ' + e.message, 'err'); }
  finally{ btn.disabled = false; btn.textContent = label; }
}
$('cap1').onclick = () => capture($('cap1'), 'raw1');
$('cap2').onclick = () => capture($('cap2'), 'raw2');

async function endCal(){
  if(!calibrating) return;
  showCal(false);
  try{ await post('/api/pause', {cup:cur, on:false}); }catch(e){}
  tick();
}
$('calCancel').onclick = async () => { await endCal(); setMsg('calMsg','Cancelled - pump control resumed.'); };
$('calSave').onclick = async () => {
  const [raw1,pct1,raw2,pct2] = CAL_FIELDS.map(f => parseFloat($(f).value));
  if([raw1,pct1,raw2,pct2].some(isNaN)){ setMsg('calMsg','Fill in both sensor readings and both tester readings.','err'); return; }
  $('calSave').disabled = true; setMsg('calMsg','Saving to board…');
  try{
    const j = await post('/api/cal', {cup:cur, raw1, pct1, raw2, pct2});
    await endCal();
    setMsg('calMsg', `Saved: 0% = raw ${j.dry} · 100% = raw ${j.wet}. Automatic watering is on.`, 'good');
  }catch(e){ setMsg('calMsg', e.message, 'err'); }
  $('calSave').disabled = false;
};

$('dClose').onclick = () => $('dlg').close();
$('dlg').addEventListener('close', () => { clearInterval(liveTimer); endCal(); });
</script></body></html>"""


@app.route("/")
def index():
    return render_template_string(PAGE)


# ---------------------------------------------------------------- main
if __name__ == "__main__":
    import sys
    if sys.stdout is None:
        # started with pythonw (the background scheduled task): no console, so log to a file
        sys.stdout = sys.stderr = open(os.path.join(DATA_DIR, "app.log"), "a", buffering=1)
        print(f"\n===== started {datetime.now().isoformat(timespec='seconds')} =====")
    if PIN in ("471903", "123456", ""):
        print("!! Change the PIN at the top of this file before exposing it publicly.\n")
    print(f"Saving data to: {DATA_DIR}")
    load_recent()
    load_pc_count()
    ports = find_ports()
    print("Ports found:", ", ".join(ports) if ports else "none yet - plug in the Arduinos")
    threading.Thread(target=port_watcher, daemon=True).start()
    print("Dashboard: http://localhost:5000     (Ctrl+C to stop)")
    app.run(host="0.0.0.0", port=5000, threaded=True)
