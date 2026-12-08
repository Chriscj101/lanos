import json, os, pickle, datetime as dt
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
S = os.path.dirname(os.path.abspath(__file__))
W = {int(k): v for k, v in json.load(open(os.path.join(S, "water.json"))).items()}
STEADY, LOSS = 27.8, 27.8 * 0.2 - 4.5
def runml(d): return max(0.0, STEADY * d - LOSS)
# unpaired manual runs (no OFF logged, length unknown) were counted as 0.5 s in water.json;
# keep them only in the high estimate
UNPAIRED = {1: 1, 9: 1, 11: 1}
for c, n in UNPAIRED.items():
    W[c]["ml_low"] = round(W[c]["ml_low"] - n * runml(0.5), 1)
# Sample 5: pulses before 18 Nov showed a moisture response -> likely delivered
P = pickle.load(open(os.path.join(S, "verify.pkl"), "rb"))
early5 = sum(1 for ts, c, e, *_ in P["events"] if c == 5 and e == "PUMP_ON" and ts < dt.datetime(2026, 11, 18))
DISC = {4, 5, 7}
GROUP = {1: "Control", 2: "Control", 3: "Control", 4: "Control", 5: "Group I", 6: "Group I", 7: "Group I", 8: "Group I",
         9: "Group II", 10: "Group II", 11: "Group II", 12: "Group II"}
CROP = {c: ("Radish" if c in (1, 2, 5, 6, 9, 10) else "Napa cabbage") for c in range(1, 13)}
COL = {"Control": "#4c72b0", "Group I": "#dd8452", "Group II": "#55a868"}
plt.rcParams.update({"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"], "font.size": 9})
fig, ax = plt.subplots(figsize=(7.5, 4.3))
xs = range(1, 13)
for c in xs:
    lo, hi = W[c]["ml_low"], W[c]["ml_high"]
    col = COL[GROUP[c]]
    if c in DISC:
        got = early5 * 4.5 if c == 5 else 0.0
        ax.bar(c, hi, color="white", edgecolor=col, hatch="///", lw=1.0)
        if got:
            ax.bar(c, got, color=col, edgecolor="k", lw=0.5)
        ax.text(c, hi + 12, f"{hi:.0f}\npumped", ha="center", va="bottom", fontsize=7.5)
    else:
        ax.bar(c, lo, color=col, edgecolor="k", lw=0.5)
        if hi > lo + 0.5:
            ax.errorbar(c, (lo + hi) / 2, yerr=(hi - lo) / 2, color="k", capsize=3, lw=0.8)
        ax.text(c, hi + 12, f"{lo:.0f}" + (f"–{hi:.0f}" if hi > lo + 0.5 else ""), ha="center", va="bottom", fontsize=7.5)
ax.set_xticks(list(xs))
ax.set_xticklabels([f"S{c}\n{'R' if CROP[c]=='Radish' else 'C'}" for c in xs])
ax.set_ylabel("Water pumped, mL")
ax.set_ylim(0, 900)
ax.set_title("Estimated water pumped to each sample, 6–29 Nov 2026", fontsize=10)
ax.grid(axis="y", alpha=0.25)
ax.legend(handles=[Patch(fc=COL["Control"], ec="k", label="Control (0% LHS-1)"),
                   Patch(fc=COL["Group I"], ec="k", label="Group I (25% LHS-1)"),
                   Patch(fc=COL["Group II"], ec="k", label="Group II (50% LHS-1)"),
                   Patch(fc="white", ec="0.3", hatch="///", label="Pumped, tube disconnected\n(did not reach plant)")],
          loc="upper right", fontsize=7.5, framealpha=0.95)
fig.text(0.01, 0.005, "R = radish, C = Napa cabbage. Range bars: unknown water from 0.1 s pulses (before 14 Nov) and runs "
         "with no logged stop. Sample 5 solid part: early pulses that did raise its moisture.\n"
         "Based on pump 3 test (1 Dec): 4.5 mL per 0.2 s pulse, 27.8 mL/s steady. Other pumps not measured.",
         fontsize=6.8, va="bottom")
fig.tight_layout(rect=(0, 0.07, 1, 1))
out = r"C:\Users\Chris\LANOS\water_per_sample.png"
fig.savefig(out, dpi=200)
print("early5 pulses", early5)
for c in xs: print(c, W[c]["n01"], W[c]["n02"], W[c]["manual"], W[c]["ml_low"], W[c]["ml_high"])
print("totals", round(sum(W[c]["ml_low"] for c in xs)), round(sum(W[c]["ml_high"] for c in xs)),
      "connected", round(sum(W[c]["ml_low"] for c in xs if c not in DISC)), round(sum(W[c]["ml_high"] for c in xs if c not in DISC)))
