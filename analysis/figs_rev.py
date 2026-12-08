import os, pickle, collections, datetime as dt
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import FancyArrowPatch, Rectangle, Polygon, Arc
from PIL import Image

S = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(S, "rev"); os.makedirs(OUT, exist_ok=True)
plt.rcParams.update({"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"], "font.size": 9})

# ---------- Fig 1: annotated stationary enclosure ----------
im = Image.open(os.path.join(S, "media", "image1.jpeg"))
fig = plt.figure(figsize=(6.5, 4.0))
ax = fig.add_axes([0.0, 0.0, 0.66, 1.0]); ax.imshow(im); ax.axis("off")
W, H = im.size
def lab(xy, txt, ty):
    ax.annotate(txt, xy=xy, xytext=(W + 30, ty), fontsize=8.5, ha="left", va="center", annotation_clip=False,
                arrowprops=dict(arrowstyle="-|>", color="yellow", lw=1.2, shrinkA=0, shrinkB=2),
                bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="0.3", lw=0.6))
lab((640, 108), "(1) LED growth lights (2)", 70)
lab((560, 268), "(2) Capacitive moisture sensor\n     (one per vessel)", 190)
lab((405, 330), "(3) Vessel holder, Group I\n     (center row)", 300)
lab((250, 470), "(4) Vessel holder, outer row\n     (Control or Group II)", 420)
lab((560, 480), "(5) Individual vinyl\n     delivery tubing", 530)
lab((140, 600), "(6) Semi-enclosed\n     plastic enclosure", 630)
fig.savefig(os.path.join(OUT, "fig1.png"), dpi=300, bbox_inches="tight"); plt.close(fig)

# ---------- Fig 3: annotated clinostat + rotation geometry ----------
im3 = Image.open(os.path.join(S, "media", "image3.jpeg"))
fig = plt.figure(figsize=(6.5, 4.6))
a1 = fig.add_axes([0.0, 0.03, 0.30, 0.94]); a1.imshow(im3); a1.axis("off")
w3, h3 = im3.size
def lab3(xy, txt, ty):
    a1.annotate(txt, xy=xy, xytext=(-25, ty), fontsize=7.5, ha="right", va="center", annotation_clip=False,
                arrowprops=dict(arrowstyle="-|>", color="k", lw=0.8, shrinkB=2),
                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="0.3", lw=0.5))
lab3((95, 260), "Horizontal plate\n(vertical axis)", 230)
lab3((70, 330), "Caps downward", 330)
lab3((95, 480), "Vertical plate\n(horizontal axis)", 470)
lab3((80, 400), "Clinostat\ndrive body", 400)
lab3((150, 620), "Six tubes\nper plate", 620)
a1.text(w3 / 2, h3 + 25, "a)", ha="center", va="top", fontsize=9)

def panel(ax, horizontal_axis):
    ax.set_xlim(-95, 95); ax.set_ylim(-120, 100); ax.set_aspect("equal"); ax.axis("off")
    if horizontal_axis:
        ax.plot([-90, 90], [0, 0], "k-.", lw=0.8); ax.text(66, -4, "rotation\naxis", ha="right", va="top", fontsize=7)
        ax.add_patch(Rectangle((-42, -72), 5, 144, fc="#d9534f", ec="k", lw=0.6))   # vertical plate (edge view)
        ax.add_patch(Rectangle((-80, -72), 38, 144, fc="0.92", ec="0.5", lw=0.6))
        ax.text(-61, 0, "drive\nbody", ha="center", va="center", fontsize=7)
        for y in (50, -50):
            ax.add_patch(Rectangle((-37, y - 14.5), 72, 29, fc="#c8c8c8", ec="k", lw=0.6))
            ax.add_patch(Polygon([[35, y - 14.5], [52, y], [35, y + 14.5]], fc="#c8c8c8", ec="k", lw=0.6))
            ax.add_patch(Rectangle((-37, y - 17), 8, 34, fc="#2c5aa0", ec="k", lw=0.6))
        ax.annotate("", xy=(60, 50), xytext=(60, 0), arrowprops=dict(arrowstyle="<->", lw=0.8))
        ax.text(63, 25, "r = 50.0 mm", fontsize=7, va="center")
        ax.text(0, 77, "caps inward (toward body)", ha="center", fontsize=7)
        ax.add_patch(Arc((80, 0), 22, 40, theta1=200, theta2=520, lw=0.9))
        ax.annotate("", xy=(82, 20), xytext=(76, 20), arrowprops=dict(arrowstyle="-|>", lw=0.9))
        ax.text(0, -88, "b) Vertical plate, horizontal axis:\ng rotates relative to tube; mean over a\nrevolution ≈ 0 (ideal)",
                ha="center", va="top", fontsize=7.5)
    else:
        ax.plot([0, 0], [-90, 90], "k-.", lw=0.8); ax.text(3, 88, "rotation axis", fontsize=7)
        ax.add_patch(Rectangle((-72, 30), 144, 5, fc="#d9534f", ec="k", lw=0.6))     # horizontal plate (edge view)
        ax.add_patch(Rectangle((-10, -80), 20, 110, fc="0.92", ec="0.5", lw=0.6))
        for x in (50, -50):
            ax.add_patch(Rectangle((x - 14.5, -30), 29, 65, fc="#c8c8c8", ec="k", lw=0.6))
            ax.add_patch(Polygon([[x - 14.5, 35], [x, 52], [x + 14.5, 35]], fc="#c8c8c8", ec="k", lw=0.6))
            ax.add_patch(Rectangle((x - 17, -38), 34, 8, fc="#2c5aa0", ec="k", lw=0.6))
        ax.annotate("", xy=(50, 62), xytext=(0, 62), arrowprops=dict(arrowstyle="<->", lw=0.8))
        ax.text(25, 66, "r = 50.0 mm", fontsize=7, ha="center")
        ax.text(50, -46, "caps\ndownward", ha="center", va="top", fontsize=7)
        ax.add_patch(Arc((0, 80), 40, 12, theta1=200, theta2=520, lw=0.9))
        ax.annotate("", xy=(4, 74), xytext=(-3, 74), arrowprops=dict(arrowstyle="-|>", lw=0.9))
        ax.text(0, -88, "c) Horizontal plate, vertical axis:\ng parallel to the axis; direction\nnot averaged",
                ha="center", va="top", fontsize=7.5)
    gx = 85
    ax.annotate("", xy=(gx, -75), xytext=(gx, -40), arrowprops=dict(arrowstyle="-|>", lw=1.6, color="#1a7a1a"))
    ax.text(gx - 4, -58, "g", color="#1a7a1a", fontsize=10, style="italic", ha="right")

a2 = fig.add_axes([0.33, 0.12, 0.33, 0.85]); panel(a2, True)
a3 = fig.add_axes([0.67, 0.12, 0.33, 0.85]); panel(a3, False)
fig.text(0.665, 0.03, r"Both: $N$ = 20 rpm, $\omega$ = 2.094 rad/s, $a_c=\omega^2 r$ = 0.219 m/s$^2$ (0.022$g$) at cutout center;"
         "\n0.156–0.283 m/s$^2$ across the 29 mm cutout (r = 35.5–64.5 mm). Not to scale.",
         ha="center", va="bottom", fontsize=7.5)
fig.savefig(os.path.join(OUT, "fig3.png"), dpi=300, bbox_inches="tight"); plt.close(fig)

# ---------- Fig 8: hourly moisture by treatment and crop ----------
import sys
if "nofig8" in sys.argv: raise SystemExit
P = pickle.load(open(os.path.join(S, "verify.pkl"), "rb"))
hs = P["hs_valid"]
pulses = collections.defaultdict(list)
for ts, c, e, *_ in P["events"]:
    if e in ("PUMP_ON", "MANUAL_ON"):
        pulses[c].append(ts)
PROB = {2, 4, 5, 7}; CAUTION = {9, 12}
def series(c):
    pts = sorted((h, s / n) for (h, cc), (s, n) in hs.items() if cc == c and n)
    xs, ys, prev = [], [], None
    for h, v in pts:
        if prev and (h - prev).total_seconds() > 3 * 3600:
            xs.append(None); ys.append(None)
        xs.append(h); ys.append(v); prev = h
    return xs, ys
GR = [("Control (0% LHS-1)", {"Radish": [1, 2], "Napa cabbage": [3, 4]}),
      ("Group I (25% LHS-1)", {"Radish": [5, 6], "Napa cabbage": [7, 8]}),
      ("Group II (50% LHS-1)", {"Radish": [9, 10], "Napa cabbage": [11, 12]})]
fig, axes = plt.subplots(3, 2, figsize=(6.5, 7.2), sharex=True, sharey=True)
for r, (g, crops) in enumerate(GR):
    for k, crop in enumerate(["Radish", "Napa cabbage"]):
        ax = axes[r][k]
        for i, c in enumerate(crops[crop]):
            col = ["#1f4e9c", "#c0392b"][i]
            xs, ys = series(c)
            ls = "--" if c in PROB else "-"
            lbl = f"Sample {c}" + (" (sensor/delivery anomaly)" if c in PROB else " (elevated readings)" if c in CAUTION else "")
            ax.plot(xs, ys, ls=ls, lw=1.0, color=col, label=lbl)
            if pulses[c]:
                ax.plot(pulses[c], [103 - 3 * i] * len(pulses[c]), "|", color=col, ms=4, mew=0.8)
        ax.axhline(40, color="0.35", ls="--", lw=0.7); ax.axhline(57, color="0.35", ls=":", lw=0.8)
        ax.set_ylim(-3, 106); ax.set_yticks([0, 20, 40, 57, 80, 100]); ax.grid(alpha=0.2)
        ax.set_title(f"{g}: {crop}", fontsize=9)
        ax.legend(fontsize=7, loc="lower left", framealpha=0.9, handlelength=2.2)
        ax.xaxis.set_major_locator(mdates.DayLocator(bymonthday=[6, 10, 14, 18, 22, 26, 29]))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d Nov"))
        ax.tick_params(labelsize=8)
        if k == 0: ax.set_ylabel("Relative moisture, %")


for ax in axes[2]:
    plt.setp(ax.get_xticklabels(), rotation=45, ha="right")
fig.tight_layout(h_pad=0.8, w_pad=0.6)
fig.savefig(os.path.join(OUT, "fig8.png"), dpi=300); plt.close(fig)
print("done")

