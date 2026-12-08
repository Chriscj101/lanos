import pickle, datetime as dt, collections, os, json
S = os.path.dirname(os.path.abspath(__file__))
P = pickle.load(open(os.path.join(S, "verify.pkl"), "rb"))
ev = sorted(P["events"], key=lambda x: x[0])
CUT = dt.datetime(2026, 11, 14, 22, 20)
a1 = collections.Counter(); a2 = collections.Counter(); man = collections.defaultdict(list)
open_m = {}
for ts, c, e, up, port, raw, pct in ev:
    if e == "PUMP_ON":
        (a1 if ts < CUT else a2)[c] += 1
    elif e == "MANUAL_ON":
        open_m[c] = (ts, up)
        man[c].append(None)
    elif e == "MANUAL_OFF" and c in open_m and man[c] and man[c][-1] is None:
        t0, u0 = open_m.pop(c)
        d = up - u0
        if not (0 < d < 5): d = (ts - t0).total_seconds()
        man[c][-1] = round(d, 2)
for c in man: man[c] = [0.5 if d is None else d for d in man[c]]
print("auto 0.1:", sum(a1.values()), "auto 0.2:", sum(a2.values()), "manual:", sum(len(v) for v in man.values()))
STEADY, PULSE2, LOSS = 27.8, 4.5, 27.8 * 0.2 - 4.5     # LOSS = spin-up loss per start, mL
def runml(d): return max(0.0, STEADY * d - LOSS)
out = {}
tot_t = 0
for c in range(1, 13):
    t = a1[c] * 0.1 + a2[c] * 0.2 + sum(man[c]); tot_t += t
    w02 = a2[c] * PULSE2
    w01_hi = a1[c] * runml(0.1)
    wm = sum(runml(d) for d in man[c])
    out[c] = dict(n01=a1[c], n02=a2[c], manual=man[c], pump_s=round(t, 1),
                  ml_02=round(w02, 1), ml_01_max=round(w01_hi, 1), ml_manual=round(wm, 1),
                  ml_low=round(w02 + wm, 1), ml_high=round(w02 + wm + w01_hi, 1))
    print(c, out[c])
print("total pump s", round(tot_t, 1))
print("total mL low/high", round(sum(o["ml_low"] for o in out.values())), round(sum(o["ml_high"] for o in out.values())))
json.dump(out, open(os.path.join(S, "water.json"), "w"), indent=1)
