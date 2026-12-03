"""Draw the charts in docs/ from the text files in results/.

Run:  pip install -r requirements-dev.txt
      python make_charts.py

Nothing is typed in by hand: every bar is parsed from a results/ file, so a chart
cannot disagree with the numbers it sits above. Run it again after a new
measurement and commit the PNGs. The charts that come from a server-specific
file (insert speed, concurrent ALTER) name the server version in their title.
"""
import glob
import os
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "results")
DOCS = os.path.join(HERE, "docs")
NUMBER = r"[\d,]+(?:\.\d+)?"


def read(name):
    with open(os.path.join(RESULTS, name), encoding="utf-8") as handle:
        return handle.read()


def newest(pattern):
    files = sorted(glob.glob(os.path.join(RESULTS, pattern)))
    if not files:
        raise SystemExit(f"No results file matches results/{pattern}. Run the measurement first.")
    return os.path.basename(files[-1])


def version_of(text):
    match = re.search(r"MariaDB version: (\S+)", text)
    return match.group(1).split("-MariaDB")[0] if match else "unknown version"


def label(ax, bars, fmt="{:,.1f}"):
    for bar in bars:
        ax.annotate(fmt.format(bar.get_height()), (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                    ha="center", va="bottom", fontsize=8, xytext=(0, 2), textcoords="offset points")


def style(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.3)
    ax.set_axisbelow(True)


def save(fig, name):
    path = os.path.join(DOCS, name)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
    print("wrote", os.path.relpath(path, HERE))


# ---- 1. bytes per row, the five split variants ----------------------------------

def chart_split():
    text = read("split_output_aya.txt")
    loaded, packed = re.split(r"#{8} AFTER OPTIMIZE", text)
    pattern = re.compile(rf"^(\w+)\s+{NUMBER}\s+{NUMBER}\s+{NUMBER}\s+({NUMBER})\s+[\d.]+%", re.M)
    a = {m.group(1): float(m.group(2)) for m in pattern.finditer(loaded)}
    b = {m.group(1): float(m.group(2)) for m in pattern.finditer(packed)}
    names = list(a)
    fig, ax = plt.subplots(figsize=(8, 4))
    x = range(len(names))
    w = 0.38
    bars1 = ax.bar([i - w / 2 for i in x], [a[n] for n in names], w, label="as loaded", color="#4c72b0")
    bars2 = ax.bar([i + w / 2 for i in x], [b[n] for n in names], w, label="after OPTIMIZE TABLE", color="#dd8452")
    label(ax, bars1)
    label(ax, bars2)
    ax.set_xticks(list(x), names)
    ax.set_ylabel("bytes per login_log row (data + index)")
    ax.set_title("What each type saves: login_log, 200,000 rows (MariaDB 13.0.2)")
    ax.legend(frameon=False)
    style(ax)
    save(fig, "chart_split_bytes_per_row.png")


# ---- 2. migration steps, both machines ---------------------------------------------

def chart_migration():
    steps = ["users.id to UUID", "login_log to UUID, UUID, INET4", "add foreign key"]
    fig, ax = plt.subplots(figsize=(7, 3.6))
    for row, (machine, name) in enumerate((("Aya", "migration_output_aya.txt"),
                                           ("Aziz", "migration_output_aziz.txt"))):
        text = read(name)
        left = 0.0
        for step, colour in zip(steps, ("#4c72b0", "#dd8452", "#55a868")):
            match = re.search(rf"^{re.escape(step)}\s+.*?([\d.]+)s\s*$", text, re.M)
            value = float(match.group(1))
            ax.barh(row, value, left=left, color=colour, label=step if row == 0 else None)
            ax.text(left + value / 2, row, f"{value:.2f}", ha="center", va="center", fontsize=8, color="white")
            left += value
        ax.text(left + 0.05, row, f"{left:.2f} s", va="center", fontsize=9)
    ax.set_yticks([0, 1], ["Aya's machine", "Aziz's machine"])
    ax.invert_yaxis()
    ax.set_xlabel("seconds, median of 3 runs (the tiny 'drop foreign key' step is left out)")
    ax.set_title("Converting 200,000 users and 200,000 logins in place (MariaDB 13.0.2)")
    ax.legend(frameon=False, fontsize=8, loc="lower right")
    ax.spines[["top", "right"]].set_visible(False)
    save(fig, "chart_migration_seconds.png")


# ---- 3. insert speed, with the spread -------------------------------------------------

def chart_insert_speed():
    name = newest("insert_speed_*.txt")
    text = read(name)
    pattern = re.compile(rf"^(\w+)\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})\s+[\d,]+\s+[\d.]+\s*$", re.M)
    rows = [(m.group(1), *(float(g) for g in m.groups()[1:4])) for m in pattern.finditer(text)]
    rows_n = re.search(r"Rows per run: ([\d,]+)", text).group(1)
    reps = re.search(r"repeats: (\d+)", text).group(1)
    fig, ax = plt.subplots(figsize=(8, 4))
    names = [r[0] for r in rows]
    med = [r[1] for r in rows]
    err = [[r[1] - r[2] for r in rows], [r[3] - r[1] for r in rows]]
    bars = ax.bar(names, med, yerr=err, capsize=4, color="#4c72b0")
    label(ax, bars, "{:.2f}")
    ax.set_ylabel(f"seconds to insert {rows_n} rows")
    ax.set_title(f"Insert time by key type (MariaDB {version_of(text)}): median, bars show min to max of {reps} runs",
                 fontsize=9)
    ax.tick_params(axis="x", labelsize=7)
    style(ax)
    save(fig, "chart_insert_speed.png")


# ---- 4. writes during the ALTER -------------------------------------------------------

def chart_concurrent_alter():
    name = newest("concurrent_alter_*.txt")
    text = read(name)
    pattern = re.compile(rf"^(\w+)\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})\s+\d+\s*$", re.M)
    rows = [(m.group(1), float(m.group(3).replace(",", "")), float(m.group(4).replace(",", "")))
            for m in pattern.finditer(text)]
    fig, ax = plt.subplots(figsize=(8, 4))
    x = range(len(rows))
    w = 0.38
    bars1 = ax.bar([i - w / 2 for i in x], [r[2] for r in rows], w, label="writes the writer could have made", color="#c0c0c0")
    bars2 = ax.bar([i + w / 2 for i in x], [r[1] for r in rows], w, label="writes that completed during the ALTER", color="#c44e52")
    label(ax, bars1, "{:,.0f}")
    label(ax, bars2, "{:,.0f}")
    ax.set_xticks(list(x), [r[0] for r in rows], fontsize=8)
    ax.set_ylabel("INSERTs during the ALTER (median)")
    ax.set_title(f"Writes while the types are converted (MariaDB {version_of(text)}); "
                 "modes the server refused are not drawn", fontsize=9)
    ax.legend(frameon=False, fontsize=8)
    style(ax)
    save(fig, "chart_concurrent_alter.png")


if __name__ == "__main__":
    os.makedirs(DOCS, exist_ok=True)
    chart_split()
    chart_migration()
    chart_insert_speed()
    chart_concurrent_alter()