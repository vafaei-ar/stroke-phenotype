#!/usr/bin/env python3
"""Generate Figure 5 from validated aggregate CDE age-sensitivity outputs."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--monthly", required=True, type=Path)
    p.add_argument("--summary", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    order = [f"D{i}" for i in range(9)]
    m = pd.read_csv(a.monthly)
    s = pd.read_csv(a.summary).set_index("definition")
    assert not m.duplicated(["month", "definition"]).any()
    assert set(m.definition) == set(s.index) == set(order)
    s = s.loc[order]
    v = m.groupby("definition")["cde_365_25"].agg(["mean", "median", "max", "count"]).loc[order]
    for col, summary_col in [("mean", "mean_365_25"), ("median", "median_365_25"),
                             ("max", "maximum_365_25"), ("count", "months_365_25")]:
        np.testing.assert_allclose(v[col], s[summary_col], rtol=0, atol=1e-12)
    best = v["mean"].idxmin()
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "pdf.fonttype": 42, "svg.fonttype": "none"})
    fig, ax = plt.subplots(figsize=(7, 3.6))
    x = np.arange(len(order))
    colors = ["#193859" if d == best else "#487bc8" for d in order]
    bars = ax.bar(x, v["mean"], width=.62, color=colors, label="Mean CDE", zorder=3)
    ax.scatter(x, v["median"], marker="D", s=42, color="#e47843",
               edgecolor="white", linewidth=.8, label="Median CDE", zorder=4)
    for i, value in enumerate(v["mean"]):
        ax.text(i, value+.003, f"{value:.3f}", ha="center", va="bottom",
                fontsize=9, fontweight="bold" if order[i] == best else "normal")
    ax.set_xticks(x, order)
    ax.set_ylabel("Composite Demographic Error (CDE)")
    ax.set_ylim(0, .16)
    ax.set_yticks(np.arange(0, .161, .02))
    ax.grid(axis="y", color="#dddddd", linewidth=.7)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.01), ncol=2,
              frameon=False, fontsize=9)
    ax.text(.99, .96, f"{best}: lowest mean CDE", transform=ax.transAxes,
            ha="right", va="top", fontsize=9)
    fig.subplots_adjust(left=.13, right=.98, bottom=.11, top=.85)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(a.out, dpi=300, facecolor="white")
    fig.savefig(a.out.with_suffix(".pdf"), facecolor="white")
    plt.close(fig)

if __name__ == "__main__":
    main()
