"""Create a print-ready Matplotlib figure using the bundled sample data."""

from pathlib import Path
import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

data = np.genfromtxt(
    Path(__file__).with_name("readings.csv"),
    delimiter=",",
    names=True,
    dtype=None,
    encoding="utf8",
)
mpl.rcParams.update(
    {
        "font.family": ["DejaVu Sans"],
        "axes.spines.top": False,
        "axes.spines.right": False,
        "pdf.fonttype": 42,
        "svg.fonttype": "none",
    }
)
fig, ax = plt.subplots(figsize=(9, 5), layout="constrained")
for field, tone, marker in zip(
    data.dtype.names[1:], ["#006c69", "#bd461e", "#3c5bb5"], ["o", "s", "^"]
):
    ax.plot(
        data["Month"],
        data[field],
        color=tone,
        linewidth=2.6,
        marker=marker,
        label=field,
    )
ax.set_title(
    "Reading volume by collection", loc="left", fontsize=19, weight="bold", pad=16
)
ax.set_ylabel("Documents per month")
ax.set_xlabel("Source · Synthetic library data", loc="left", labelpad=14)
ax.set_ylim(bottom=0)
ax.grid(axis="y", color="#dfe6ec")
ax.set_axisbelow(True)
ax.legend(frameon=False, ncol=3, loc="upper left")
for ext in ("svg", "pdf", "png"):
    fig.savefig(f"matplotlib.{ext}", dpi=180)
