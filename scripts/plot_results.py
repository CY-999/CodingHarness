"""Redraw the public research figures with Python 3.11+ and its standard library."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
WIDTH = 1080
INK, SOFT, GRID = "#24363e", "#495d65", "#d7e0e2"
TEAL, SLATE, SAND = "#38746c", "#647e93", "#e0cda7"
PALE, MIST = "#eef5f3", "#f1f4f7"
ARM_NAMES = {"A": "Baseline", "B": "Reliable Runtime", "C": "Runtime + fallback", "A+": "Baseline + fallback"}


def element(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()})


def label(parent, x, y, value, size=17, *, weight=400, color=INK, anchor="start"):
    item = element(parent, "text", x=x, y=y, font_size=size, font_weight=weight,
                   text_anchor=anchor, fill=color)
    item.text = str(value)


def box(parent, x, y, w, h, fill, *, stroke="none", radius=0):
    element(parent, "rect", x=x, y=y, width=w, height=h, fill=fill, stroke=stroke, rx=radius)


def line(parent, x1, y1, x2, y2, color=GRID):
    element(parent, "line", x1=x1, y1=y1, x2=x2, y2=y2, stroke=color, stroke_width=1)


def figure(title, subtitle, description, height):
    svg = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "width": str(WIDTH),
                            "height": str(height), "viewBox": f"0 0 {WIDTH} {height}",
                            "role": "img", "aria-labelledby": "title description",
                            "font-family": "Arial, Helvetica, sans-serif"})
    element(svg, "title", id="title").text = title
    element(svg, "desc", id="description").text = description
    box(svg, 0, 0, WIDTH, height, "white")
    label(svg, 32, 48, title, 34, weight=700)
    label(svg, 33, 81, subtitle, 18, color=SOFT)
    return svg


def key(svg, x, y, fill, name):
    box(svg, x, y-13, 15, 15, fill, stroke=GRID if fill.startswith("url") else "none")
    label(svg, x+23, y, name, 15, color=SOFT)


def table_rows(path, first_column):
    rows = (line.strip().strip("|").split("|") for line in path.read_text("utf-8").splitlines()
            if line.lstrip().startswith("|"))
    return [[cell.strip() for cell in row] for row in rows if row[0].strip() == first_column]


def calibration():
    doc = ROOT / "docs/budget-calibration.md"
    names = ("Full request bytes", "Settled prefix + new bytes")
    values, under, counts = [], [], []
    for source in ("完整字节规则", "已结算前缀加增量字节"):
        row, = table_rows(doc, source)
        values.append(float(row[1].replace(",", "")))
        low, high = map(int, row[-1].split("/"))
        under.append(low)
        counts.append(low + high)
    if len(set(counts)) != 1:
        raise ValueError("Calibration estimators used different numbers of requests")
    svg = figure("Prompt budget calibration",
                 f"Causal replay of {counts[0]} completed requests across five development tasks.",
                 "Source: docs/budget-calibration.md. Mean absolute error of two pre-request input-token "
                 "estimates against settled API usage, with equal weight per request.", 356)
    x, w, maximum = 309, 658, 40000
    label(svg, x, 127, "Mean absolute error (input tokens per request)", 18, weight=700)
    for tick in range(0, maximum+1, 10000):
        pos = x + w*tick/maximum
        line(svg, pos, 145, pos, 260)
        label(svg, pos, 285, f"{tick:,}", 15, anchor="middle", color=SOFT)
    for i, (name, value, color) in enumerate(zip(names, values, [SLATE, TEAL])):
        y = 161+i*60
        label(svg, 33, y+21, name, 19)
        length = value / maximum * w
        box(svg, x, y, length, 28, color)
        label(svg, x+length+9, y+21, f"{value:,.2f}", 18, weight=700)
    line(svg, 32, 303, 1048, 303)
    improvement = 100 * (1 - values[1]/values[0])
    label(svg, 33, 334, f"MAE fell {improvement:.1f}%.  Underestimates per {counts[0]} requests: "
          f"{under[0]} for full bytes and {under[1]} for the settled-prefix estimate.", 17, color=SOFT)
    return svg


def benchmark(data):
    n = data["denominator"]
    if len(data["cases"]) != n:
        raise ValueError("Formal benchmark denominator differs from case manifest")
    svg = figure("Official repair outcomes",
                 f"SWE-bench Lite subset · {n} preregistered cases per method · full-context inference.",
                 "Source: experiments/benchmark-results.json, primary per-case outcomes. Bars partition all "
                 "registrations. Denominator-specific resolved rates are shown at right.", 452)
    defs = element(svg, "defs")
    hatch = element(defs, "pattern", id="restricted", patternUnits="userSpaceOnUse", width=6, height=6)
    box(hatch, 0, 0, 6, 6, "#eef1f1")
    element(hatch, "path", d="M-1 1 L1 -1 M0 6 L6 0 M5 7 L7 5", stroke="#95a3a6", fill="none")
    colors = [TEAL, SLATE, SAND, "url(#restricted)"]
    categories = ["resolved", "unresolved", "empty_patch", "restricted"]
    for pos, color, name in zip([33, 175, 425, 621], colors,
                                ["Resolved", "Unresolved with patch", "Empty prediction", "Restricted (unrun)"]):
        key(svg, pos, 122, color, name)
    start, span = 249, 534
    label(svg, start, 166, "Registered cases (count)", 17, weight=700)
    label(svg, 920, 166, "Resolved rate", 17, weight=700, anchor="middle")
    label(svg, 856, 193, "Registered", 15, color=SOFT, anchor="middle")
    label(svg, 998, 193, "Scored", 15, color=SOFT, anchor="middle")
    for tick in (0, 15, 30, 45, 60):
        x = start + span*tick/n
        line(svg, x, 202, x, 385)
        label(svg, x, 193, tick, 15, anchor="middle", color=SOFT)
    for row, (arm, name) in enumerate(ARM_NAMES.items()):
        counts = Counter(case["outcomes"][arm] for case in data["cases"])
        stats = data["performance"][arm]
        if set(counts)-set(categories) or counts["empty_patch"] != stats["empty_predictions"]:
            raise ValueError(f"Unexpected grading outcomes for {arm}")
        y = 212 + row*46
        label(svg, 33, y+22, arm, 19, weight=700)
        label(svg, 78, y+22, name, 18)
        x = start
        for status, color in zip(categories, colors):
            k = counts[status]
            length = span*k/n
            if k:
                box(svg, x, y, length, 28, color)
                if length >= 29:
                    label(svg, x+length/2, y+20, k, 17, weight=700, anchor="middle",
                          color="white" if color in [TEAL, SLATE] else INK)
            x += length
        for pos, denominator in [(856, n), (998, stats["scored"])]:
            label(svg, pos, y+20, f"{100*counts['resolved']/denominator:.1f}%", 19, anchor="middle")
    line(svg, 32, 400, 1048, 400)
    scored = {row["scored"] for row in data["performance"].values()}
    scored_n, = scored
    label(svg, 33, 431, f"Registered denominator = {n}.  Scored denominator = {scored_n}, including empty predictions.  "
          f"The same {n-scored_n} cases were restricted in every arm.", 16, color=SOFT)
    return svg


def terminal(data):
    svg = figure("Terminal patch delivery", "Zero additional model calls · original trajectories and predictions reused.",
                 "Source: experiments/benchmark-results.json, per-run delivery receipts and primary per-case "
                 "outcomes. Each square represents one newly delivered terminal prediction.", 371)
    key(svg, 33, 122, TEAL, "Newly resolved")
    key(svg, 235, 122, "#d7e2e5", "Delivered, unresolved")
    label(svg, 336, 166, "One square per additional prediction", 16, color=SOFT)
    for i, (source, target) in enumerate([("A", "A+"), ("B", "C")]):
        eligible = [c for c in data["cases"] if c["runs"].get(source, {}).get("delivery", {}).get("source") == "fallback"]
        if any(c["outcomes"][source] != "empty_patch" or c["outcomes"][target] not in ("resolved", "unresolved")
               for c in eligible):
            raise ValueError("Unexpected fallback source or ungraded terminal prediction")
        recovered = sum(c["outcomes"][target] == "resolved" for c in eligible)
        if len(eligible) != data["performance"][target]["added_fallback_predictions"]:
            raise ValueError("Fallback receipts disagree with the formal results")
        y = 184 + i*68
        label(svg, 33, y+23, f"{source} → {target}", 20, weight=700)
        label(svg, 123, y+23, ARM_NAMES[source], 18)
        for j in range(len(eligible)):
            box(svg, 336+40*j, y, 32, 32, TEAL if j<recovered else "#d7e2e5", radius=3)
        label(svg, 772, y+16, f"{len(eligible)} delivered   /   {recovered} newly resolved", 18, weight=700)
        before = data["performance"][source]["empty_predictions"]
        after = data["performance"][target]["empty_predictions"]
        label(svg, 772, y+39, f"Empty predictions: {before} → {after}", 15, color=SOFT)
    line(svg, 32, 320, 1048, 320)
    converted = [set(c["instance"] for c in data["cases"] if c["outcomes"][source] != "resolved"
                     and c["outcomes"][target] == "resolved") for source, target in [("A", "A+"), ("B", "C")]]
    shared = sorted(set.intersection(*converted))
    label(svg, 33, 352, f"Both methods recovered the same {len(shared)} cases: {', '.join(shared)}.", 17, color=SOFT)
    return svg


def context():
    doc = ROOT / "docs/context-tables.md"
    metrics = []
    ns = []
    for source in ("新题 Full", "新题 Mask"):
        rows = table_rows(doc, source)
        row, = [r for r in rows if re.fullmatch(r"[\d,]+ / [\d,]+", r[1])]
        sample, = [r for r in rows if len(r) == 11 and all(field.isdigit() for field in r[1:5])]
        ns.append(int(sample[1]))
        inputs = int(row[1].split("/")[0].replace(",", ""))
        hits, total = map(int, row[3].split()[0].split("/"))
        if inputs != total:
            raise ValueError("Cache token denominator differs from total input")
        metrics.append((inputs, 100*hits/total, float(row[4])))
    if len(set(ns)) != 1:
        raise ValueError("Development cohorts differ")
    svg = figure("Observation masking and cache reuse",
                 f"Full context and observation masking on the same {ns[0]} development tasks. Bars show pooled usage.",
                 "Source: docs/context-tables.md, measured token and resource usage. Three zero-based "
                 "comparisons of pooled input, input-weighted provider cache hit rate and actual API cost.", 408)
    key(svg, 33, 121, TEAL, "Full context")
    key(svg, 195, 121, SLATE, "Observation masking")
    specs = [("Input tokens", 3_000_000, ["0", "1.5M", "3M"], lambda v: f"{int(v):,}"),
             ("Cache hit rate (%)", 100, ["0", "50", "100"], lambda v: f"{v:.2f}%"),
             ("Actual API cost (CNY)", 1.2, ["0", "0.6", "1.2"], lambda v: f"{v:.5f}")]
    for index, (name, maximum, ticks, fmt) in enumerate(specs):
        x, w = 35+index*351, 278
        label(svg, x, 169, name, 20, weight=700)
        for i, tick in enumerate(ticks):
            pos = x + w*i/2
            line(svg, pos, 185, pos, 291)
            label(svg, pos, 317, tick, 15, anchor="middle", color=SOFT)
        for i, row in enumerate(metrics):
            value = row[index]
            length = value/maximum*w
            y = 194 + i*52
            box(svg, x, y, length, 29, [TEAL, SLATE][i])
            if length >= 85:
                label(svg, x+length-8, y+21, fmt(value), 17, color="white", anchor="end", weight=700)
            else:
                label(svg, x+length+6, y+21, fmt(value), 17, weight=700)
    line(svg, 32, 347, 1048, 347)
    label(svg, 33, 382, f"Masking reduced total input by {100*(1-metrics[1][0]/metrics[0][0]):.1f}%. "
          f"Its observed API cost was {metrics[1][2]/metrics[0][2]:.2f} times the full-context cost.", 18, color=SOFT)
    return svg


def architecture():
    svg = figure("Execution and patch delivery",
                 "Model-generated commands run in Docker. A separate checkout and process grade the selected prediction.",
                 "The mini-SWE-agent loop calls DeepSeek under a request budget, executes tools in offline Docker, "
                 "and delivers an active or verified terminal patch to independent SWE-bench grading.", 502)
    marker = element(element(svg, "defs"), "marker", id="arrow", viewBox="0 0 10 10",
                     refX=9, refY=5, markerWidth=7, markerHeight=7, orient="auto-start-reverse")
    element(marker, "path", d="M0 0 L10 5 L0 10 Z", fill=SOFT)

    def arrow(path, both=False):
        attrs = {"marker_start": "url(#arrow)"} if both else {}
        element(svg, "path", d=path, fill="none", stroke=SOFT, stroke_width=1.6,
                marker_end="url(#arrow)", **attrs)

    def node(x, y, w, title, detail, *, shade=PALE):
        box(svg, x, y, w, 61, shade, stroke="#b5c6c7", radius=5)
        label(svg, x+w/2, y+25, title, 17, weight=700, anchor="middle")
        label(svg, x+w/2, y+46, detail, 14, color=SOFT, anchor="middle")

    box(svg, 32, 112, 721, 323, "#f9fbfa", stroke=GRID, radius=7)
    box(svg, 793, 112, 255, 323, "#f8fafb", stroke=GRID, radius=7)
    label(svg, 49, 142, "Inference controller", 20, weight=700)
    label(svg, 809, 142, "Independent scoring", 20, weight=700)
    label(svg, 809, 166, "Separate environment", 15, color=SOFT)
    label(svg, 148, 172, "Issue and base commit", 15, color=SOFT, anchor="middle")
    arrow("M148 177 V196")
    node(50, 199, 196, "mini-SWE-agent loop", "Full context and tool actions")
    node(283, 199, 186, "Request budget", "Reserve, then settle usage")
    node(504, 199, 230, "Model interface", "DeepSeek API and usage")
    arrow("M249 224 H280", both=True)
    arrow("M472 224 H501", both=True)
    node(50, 327, 196, "Docker workspace", "Offline command execution")
    arrow("M148 263 V324", both=True)
    node(274, 327, 204, "Workspace checkpoint", "Capture and action receipt")
    arrow("M249 358 H271")
    node(504, 327, 230, "Patch delivery", "Active or SHA-checked fallback")
    arrow("M481 358 H501")
    arrow("M249 248 H264 V292 H619 V324")
    label(svg, 445, 284, "Active submission", 15, color=SOFT, anchor="middle")
    label(svg, 375, 410, "Terminal workspace state", 14, color=SOFT, anchor="middle")
    node(809, 327, 223, "SWE-bench 5.0.2", "Fresh evaluation container", shade=MIST)
    arrow("M737 358 H806")
    label(svg, 772, 344, "Patch", 15, color=SOFT, anchor="middle")
    node(809, 199, 223, "Official verdict", "Resolved or unresolved", shade=MIST)
    arrow("M921 324 V263")
    label(svg, 920, 410, "No model key or return path.", 14, color=SOFT, anchor="middle")
    label(svg, 33, 474, "Fallback requires a completed action and a verified terminal capture. Active delivery retains the model's original patch.", 16, color=SOFT)
    return svg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "figures")
    args = parser.parse_args()
    data = json.loads((ROOT / "experiments/benchmark-results.json").read_text("utf-8"))
    figures = {"architecture": architecture(), "budget-calibration": calibration(), "benchmark-results": benchmark(data),
               "terminal-delivery": terminal(data), "context-cache-tradeoff": context()}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for name, svg in figures.items():
        ET.indent(svg)
        (args.output_dir / f"{name}.svg").write_bytes(ET.tostring(svg, encoding="utf-8", xml_declaration=True) + b"\n")


if __name__ == "__main__":
    main()
