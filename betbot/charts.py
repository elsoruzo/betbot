"""Tiny dependency-free SVG chart renderer.

The Mini App is served as one static HTML file; adding matplotlib to the VM image for a
handful of charts is not worth it. These functions return SVG strings that can be inlined
directly. Dark theme to match webapp/index.html.
"""
from __future__ import annotations

import math
from html import escape

BG = "#0b1020"
PANEL = "#111a2e"
GRID = "#22304a"
TEXT = "#cbd5e1"
MUTED = "#7c8aa5"
ACCENT = "#4cc9f0"
GREEN = "#4ade80"
RED = "#f87171"
AMBER = "#fbbf24"
PURPLE = "#a78bfa"
PALETTE = (ACCENT, GREEN, AMBER, RED, PURPLE, "#f472b6", "#38bdf8")


def _fmt(v: float, digits: int = 2) -> str:
    if v is None or not math.isfinite(v):
        return "-"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 100:
        return f"{v:.1f}"
    return f"{v:.{digits}f}".rstrip("0").rstrip(".")


def _text(x, y, s, size=12, fill=TEXT, anchor="start", weight="normal", opacity=1.0):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="ui-sans-serif,system-ui,Segoe UI,'
            f'Roboto,sans-serif" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}" opacity="{opacity}">{escape(str(s))}</text>')


def _frame(width, height, title=""):
    out = [f'<rect x="0" y="0" width="{width}" height="{height}" rx="12" fill="{BG}"/>',
           f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="11" fill="none" '
           f'stroke="{GRID}" stroke-width="1"/>']
    if title:
        out.append(_text(16, 24, title, 14, TEXT, weight="600"))
    return out


def empty_chart(message: str, width: int = 720, height: int = 220) -> str:
    out = _frame(width, height, "No data")
    out.append(_text(width / 2, height / 2, message, 13, MUTED, anchor="middle"))
    return _svg(width, height, out)


def _svg(width, height, parts) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img">' + "".join(parts) + "</svg>")


# --------------------------------------------------------------- line chart ---

def line_chart(series, title="", width=720, height=280, y_label="", x_labels=None,
               zero_line=False, digits=2) -> str:
    """series: [{"name": str, "values": [numbers], "color": optional}]"""
    series = [s for s in series if s.get("values")]
    if not series:
        return empty_chart("Add more observations to draw this chart", width, height)
    length = max(len(s["values"]) for s in series)
    vals = [v for s in series for v in s["values"] if v is not None]
    lo, hi = min(vals), max(vals)
    if zero_line:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 58, width - 18, 46, height - 38
    pw, ph = right - left, bottom - top
    out = _frame(width, height, title)
    for i in range(5):
        y = top + ph * i / 4
        val = hi - (hi - lo) * i / 4
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" '
                   f'stroke="{GRID}" stroke-width="1" opacity="0.7"/>')
        out.append(_text(left - 8, y + 4, _fmt(val, digits), 10, MUTED, anchor="end"))
    if zero_line and lo < 0 < hi:
        y0 = top + ph * (hi - 0) / (hi - lo)
        out.append(f'<line x1="{left}" y1="{y0:.1f}" x2="{right}" y2="{y0:.1f}" '
                   f'stroke="{TEXT}" stroke-width="1" stroke-dasharray="4 4" opacity="0.45"/>')
    if x_labels:
        step = max(1, len(x_labels) // 7)
        for i in range(0, len(x_labels), step):
            x = left + pw * i / max(length - 1, 1)
            out.append(_text(x, bottom + 18, str(x_labels[i])[:12], 10, MUTED, anchor="middle"))
    for si, s in enumerate(series):
        color = s.get("color") or PALETTE[si % len(PALETTE)]
        pts = []
        for i, v in enumerate(s["values"]):
            if v is None:
                continue
            x = left + pw * i / max(length - 1, 1)
            y = top + ph * (hi - v) / (hi - lo)
            pts.append(f"{x:.1f},{y:.1f}")
        if len(pts) > 1:
            out.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" '
                       f'stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>')
        if pts:
            x, y = pts[-1].split(",")
            out.append(f'<circle cx="{x}" cy="{y}" r="3.4" fill="{color}"/>')
        lx = left + si * min(150, pw / max(len(series), 1))
        out.append(f'<rect x="{lx:.0f}" y="{height - 16}" width="9" height="3" rx="1.5" fill="{color}"/>')
        out.append(_text(lx + 13, height - 11, s["name"], 10, MUTED))
    if y_label:
        out.append(_text(12, top - 8, y_label, 10, MUTED))
    return _svg(width, height, out)


# ---------------------------------------------------------------- bar chart ---

def bar_chart(categories, groups, title="", width=720, height=300, digits=2,
              suffix="", max_value=None) -> str:
    """Grouped vertical bars. groups: [{"name", "values", "color"?}]"""
    if not categories or not groups:
        return empty_chart("No categories to plot", width, height)
    top_val = max_value or max([v for g in groups for v in g["values"] if v is not None] or [1])
    if top_val <= 0:
        top_val = 1
    left, right, top, bottom = 54, width - 18, 46, height - 58
    pw, ph = right - left, bottom - top
    out = _frame(width, height, title)
    out.append(f'<line x1="{left}" y1="{bottom}" x2="{right}" y2="{bottom}" stroke="{GRID}"/>')
    for i in range(5):
        y = top + ph * i / 4
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" stroke="{GRID}" '
                   f'opacity="0.5"/>')
        out.append(_text(left - 8, y + 4, _fmt(top_val * (1 - i / 4), digits), 10, MUTED, anchor="end"))
    ng, nc = len(groups), len(categories)
    slot = pw / nc
    bar_w = min(30.0, slot * 0.72 / ng)
    for ci, cat in enumerate(categories):
        cx = left + slot * (ci + 0.5)
        for gi, g in enumerate(groups):
            v = g["values"][ci] if ci < len(g["values"]) else 0
            h = ph * max(v, 0) / top_val
            x = cx - (ng * bar_w) / 2 + gi * bar_w + 1.5
            color = g.get("color") or PALETTE[gi % len(PALETTE)]
            out.append(f'<rect x="{x:.1f}" y="{bottom - h:.1f}" width="{bar_w - 3:.1f}" '
                       f'height="{h:.1f}" rx="2.5" fill="{color}" opacity="0.9"/>')
            if v:
                out.append(_text(x + (bar_w - 3) / 2, bottom - h - 5,
                                 _fmt(v, digits) + suffix, 9, MUTED, anchor="middle"))
        out.append(_text(cx, bottom + 17, str(cat)[:14], 10, MUTED, anchor="middle"))
    for gi, g in enumerate(groups):
        lx = left + gi * min(160, pw / max(ng, 1))
        out.append(f'<rect x="{lx:.0f}" y="{height - 20}" width="9" height="3" rx="1.5" '
                   f'fill="{g.get("color") or PALETTE[gi % len(PALETTE)]}"/>')
        out.append(_text(lx + 13, height - 15, g["name"], 10, MUTED))
    return _svg(width, height, out)


# ----------------------------------------------------------------- heatmap ---

def heatmap(matrix, row_labels, col_labels, title="", width=560, height=480,
            max_value=None) -> str:
    if not matrix:
        return empty_chart("No matrix", width, height)
    rows, cols = len(matrix), len(matrix[0])
    left, top, right, bottom = 44, 62, width - 12, height - 30
    cw, ch = (right - left) / cols, (bottom - top) / rows
    hi = max_value or max((v for row in matrix for v in row), default=1) or 1
    out = _frame(width, height, title)
    for j, lab in enumerate(col_labels):
        out.append(_text(left + cw * (j + 0.5), top - 8, str(lab), 10, MUTED, anchor="middle"))
    for i, lab in enumerate(row_labels):
        out.append(_text(left - 6, top + ch * (i + 0.5) + 3, str(lab), 10, MUTED, anchor="end"))
    for i in range(rows):
        for j in range(cols):
            v = matrix[i][j] / hi if hi else 0
            v = max(0.0, min(1.0, v))
            # deep blue -> cyan -> amber
            if v < 0.5:
                t = v / 0.5
                r, g, b = int(17 + t * 59), int(30 + t * 171), int(60 + t * 180)
            else:
                t = (v - 0.5) / 0.5
                r, g, b = int(76 + t * 175), int(201 - t * 12), int(240 - t * 176)
            x, y = left + cw * j, top + ch * i
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cw - 1:.1f}" height="{ch - 1:.1f}" '
                       f'fill="rgb({r},{g},{b})" opacity="0.92"/>')
            pct = matrix[i][j] * 100
            if pct >= 1.5:
                ink = "#0b1020" if v > 0.45 else TEXT
                out.append(_text(x + cw / 2, y + ch / 2 + 3, f"{pct:.1f}", 9, ink, anchor="middle"))
    out.append(_text(left, height - 10, "home goals ->", 9, MUTED))
    out.append(_text(width - 12, height - 10, "score probability %", 9, MUTED, anchor="end"))
    return _svg(width, height, out)


# ----------------------------------------------------------------- scatter ---

def scatter(points, title="", width=520, height=420, x_label="predicted",
            y_label="observed", diagonal=True) -> str:
    """points: [(x, y, label?)] all in 0..1."""
    if not points:
        return empty_chart("No calibration points", width, height)
    left, right, top, bottom = 52, width - 18, 44, height - 42
    pw, ph = right - left, bottom - top
    out = _frame(width, height, title)
    for i in range(5):
        gx, gy = left + pw * i / 4, top + ph * i / 4
        out.append(f'<line x1="{gx:.1f}" y1="{top}" x2="{gx:.1f}" y2="{bottom}" stroke="{GRID}" opacity="0.55"/>')
        out.append(f'<line x1="{left}" y1="{gy:.1f}" x2="{right}" y2="{gy:.1f}" stroke="{GRID}" opacity="0.55"/>')
        out.append(_text(gx, bottom + 16, f"{i * 25}%", 9, MUTED, anchor="middle"))
        out.append(_text(left - 8, gy + 3, f"{100 - i * 25}%", 9, MUTED, anchor="end"))
    if diagonal:
        out.append(f'<line x1="{left}" y1="{bottom}" x2="{right}" y2="{top}" stroke="{TEXT}" '
                   f'stroke-dasharray="5 5" opacity="0.5"/>')
    for x, y, *rest in points:
        px, py = left + pw * max(0.0, min(1.0, x)), bottom - ph * max(0.0, min(1.0, y))
        n = rest[0] if rest else 1
        radius = 3 + min(6, math.log(max(n, 1)) * 1.6)
        color = GREEN if y >= x else AMBER
        tip = escape(f"{x:.1%} predicted, {y:.1%} observed, n={n}")
        out.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{radius:.1f}" fill="{color}" '
                   f'opacity="0.75" stroke="{BG}" stroke-width="1"><title>{tip}</title></circle>')
    out.append(_text(left, height - 10, x_label, 10, MUTED))
    out.append(_text(width - 12, top - 8, y_label, 10, MUTED, anchor="end"))
    return _svg(width, height, out)


# ------------------------------------------------------------------- donut ---

def donut(parts, title="", width=380, height=300, centre="") -> str:
    parts = [(str(label), max(float(v), 0.0), (color or PALETTE[i % len(PALETTE)]))
             for i, (label, v, color) in enumerate(parts)]
    total = sum(v for _, v, _ in parts)
    if total <= 0:
        return empty_chart("No probabilities", width, height)
    cx, cy, r, stroke = width / 2, height / 2 + 10, 86, 26
    circ = 2 * math.pi * r
    out = _frame(width, height, title)
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{GRID}" stroke-width="{stroke}"/>')
    offset = 0.0
    for label, v, color in parts:
        seg = circ * v / total
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" '
                   f'stroke-width="{stroke}" stroke-dasharray="{max(seg - 2, 0.5):.2f} {circ:.2f}" '
                   f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 {cx} {cy})" '
                   f'stroke-linecap="butt"/>')
        offset += seg
    if centre:
        out.append(_text(cx, cy + 6, centre, 22, TEXT, anchor="middle", weight="700"))
    for i, (label, v, color) in enumerate(parts):
        y = height - 18 - (len(parts) - 1 - i) * 17
        out.append(f'<rect x="16" y="{y - 8}" width="9" height="9" rx="2" fill="{color}"/>')
        out.append(_text(31, y, f"{label} {v:.1%}", 10, MUTED))
    return _svg(width, height, out)


# --------------------------------------------------------------- dashboard ---

def dashboard(panels, columns: int = 2, gap: int = 10) -> str:
    """Compose full SVG charts into one SVG grid. Each panel is a complete <svg> string."""
    panels = [p for p in panels if p]
    if not panels:
        return empty_chart("No panels")
    sizes = []
    for p in panels:
        try:
            head = p.split(">", 1)[0]
            w = int(head.split('width="')[1].split('"')[0])
            h = int(head.split('height="')[1].split('"')[0])
        except (IndexError, ValueError):
            w, h = 720, 280
        sizes.append((w, h))
    col_w = max(w for w, _ in sizes)
    rows = (len(panels) + columns - 1) // columns
    row_heights = []
    for r in range(rows):
        row_heights.append(max(sizes[r * columns + c][1] for c in range(columns)
                               if r * columns + c < len(panels)))
    width = col_w * columns + gap * (columns + 1)
    height = sum(row_heights) + gap * (rows + 1)
    out = [f'<rect width="{width}" height="{height}" rx="14" fill="{BG}"/>']
    y = gap
    for r in range(rows):
        x = gap
        for c in range(columns):
            i = r * columns + c
            if i >= len(panels):
                break
            inner = panels[i]
            body = inner[inner.find(">") + 1:inner.rfind("</svg>")]
            w, h = sizes[i]
            out.append(f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
                       f'{body}</svg>')
            x += col_w + gap
        y += row_heights[r] + gap
    return _svg(width, height, out)
