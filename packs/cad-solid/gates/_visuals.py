# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for cad-solid gates (pure stdlib)."""
from __future__ import annotations

import html
from typing import Any, Sequence

_PAPER = "#ffffff"
_INK = "#111827"
_MUTED = "#4b5563"
_GRID = "#d1d5db"
_NAVY = "#1e3a5f"
_RUST = "#b91c1c"
_GREEN = "#15803d"
_OCHRE = "#b45309"


def _e(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v: float) -> str:
    if abs(v) < 1e-12:
        return "0"
    if abs(v) >= 100 or abs(v) == int(v):
        return f"{v:.0f}"
    return f"{v:.2g}"


def _write_svg(ctx: Any, filename: str, content: str) -> str:
    path = ctx.out_path("cad-solid", filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def _frame(title: str, xlabel: str, ylabel: str,
           xlo: float, xhi: float, ylo: float, yhi: float,
           body: str, *, w: int = 520, h: int = 260,
           y_labels: Sequence[tuple[float, str]] | None = None) -> str:
    ml, mr, mt, mb = 64.0, 20.0, 34.0, 46.0
    pw, ph = w - ml - mr, h - mt - mb
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="21" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
    ]
    for k in range(6):
        t = k / 5.0
        gx = ml + t * pw
        xv = xlo + t * (xhi - xlo)
        out.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
        out.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
        out.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{_e(_fmt(xv))}</text>')
    if y_labels is not None:
        for t, lbl in y_labels:
            gy = mt + ph - t * ph
            out.append(f'  <line x1="{ml:.1f}" y1="{gy:.1f}" x2="{ml + pw:.1f}" y2="{gy:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            out.append(f'  <text x="{ml - 7:.1f}" y="{gy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(lbl)}</text>')
    else:
        for k in range(5):
            t = k / 4.0
            gy = mt + ph - t * ph
            yv = ylo + t * (yhi - ylo)
            out.append(f'  <line x1="{ml:.1f}" y1="{gy:.1f}" x2="{ml + pw:.1f}" y2="{gy:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            out.append(f'  <line x1="{ml - 4:.1f}" y1="{gy:.1f}" x2="{ml:.1f}" y2="{gy:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            out.append(f'  <text x="{ml - 7:.1f}" y="{gy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(_fmt(yv))}</text>')
    out.append(body)
    out.extend([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">{_e(xlabel)}</text>',
        f'  <text x="15" y="{mt + ph / 2:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle" '
        f'transform="rotate(-90 15 {mt + ph / 2:.1f})">{_e(ylabel)}</text>',
        "</svg>\n",
    ])
    return "\n".join(out)


def bounding_svg(ctx: Any, *, bbox: Sequence[float], limit: Sequence[float],
                 worst: float, passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    ratios = [(bbox[i] / limit[i] * 100.0) if limit[i] > 0 else 150.0 for i in range(3)]
    xhi = max(115.0, max(ratios) * 1.15)
    sc = pw / xhi
    lx = ml + 100.0 * sc
    bars = [f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(0.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>']
    for i, ax in enumerate(("X", "Y", "Z")):
        y = mt + 20.0 + i * 52.0
        col = _NAVY if ratios[i] <= 100.0 else _RUST
        bw = min(pw, ratios[i] * sc)
        bars.append(f'  <rect x="{ml:.1f}" y="{y:.1f}" width="{max(2.0, bw):.1f}" height="30" fill="{col}" fill-opacity="0.78"/>')
        bars.append(f'  <text x="{ml + min(pw - 95, bw) + 6:.1f}" y="{y + 19:.1f}" fill="{_INK}" font-size="9.5">{bbox[i]:.1f} / {limit[i]:.1f} mm ({ratios[i]:.0f}%)</text>')
    bars.append(f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>')
    svg = _frame(
        f"cad.bounding: envelope {bbox[0]:.1f}x{bbox[1]:.1f}x{bbox[2]:.1f} mm (peak {worst * 100:.0f}%)",
        "Envelope utilisation (%)", "Axis", 0.0, xhi, 0.0, 1.0, "\n".join(bars),
        y_labels=[(0.81, "X"), (0.52, "Y"), (0.23, "Z")],
    )
    return _write_svg(ctx, "cad-bounding.svg", svg)


def wall_thickness_svg(ctx: Any, *, distances: Sequence[float], limit: float,
                       worst_value: float, worst_part: str,
                       worst_point: Sequence[float], sampled: int, cast: int,
                       passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    vals = [float(v) for v in distances if v > 0.0]
    hi = max(limit * 2.5, min(max(vals) if vals else limit * 2.0, max(limit * 6.0, worst_value * 3.0)), 1.0)
    n_bins = 20
    bins = [0] * n_bins
    for v in vals:
        bins[min(n_bins - 1, max(0, int((v / hi) * n_bins)))] += 1
    yhi = max(max(bins), 1) * 1.18
    bw = pw / n_bins
    bars = []
    for i, cnt in enumerate(bins):
        bh = (cnt / yhi) * ph
        bx = ml + i * bw
        by = mt + ph - bh
        col = _RUST if ((i + 0.5) * hi / n_bins) < limit else _NAVY
        bars.append(f'  <rect x="{bx + 0.8:.1f}" y="{by:.1f}" width="{max(1.0, bw - 1.6):.1f}" height="{max(0.5, bh):.1f}" fill="{col}" fill-opacity="0.78"/>')
    lx = ml + max(0.0, min(1.0, limit / hi)) * pw
    mx = ml + max(0.0, min(1.0, worst_value / hi)) * pw
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(0.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_RUST}" fill-opacity="0.08"/>',
        *bars,
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <line x1="{mx:.1f}" y1="{mt:.1f}" x2="{mx:.1f}" y2="{mt + ph:.1f}" stroke="{_GREEN if passed else _RUST}" stroke-width="1.8"/>',
        f'  <text x="{lx + 5:.1f}" y="{mt + 16:.1f}" fill="{_RUST}" font-size="9.5">min limit {limit:.2f} mm</text>',
        f'  <text x="{mx + 5:.1f}" y="{mt + 30:.1f}" fill="{_INK}" font-size="9.5" font-weight="600">thinnest {worst_value:.3f} mm</text>',
    ])
    svg = _frame(
        f"cad.wall_thickness: ray-cast distribution ({sampled}/{cast} hits, min {worst_value:.3f} mm)",
        "Measured wall thickness (mm)", "Ray hits", 0.0, hi, 0.0, yhi, body,
    )
    return _write_svg(ctx, "cad-wall-thickness.svg", svg)


def mesh_scorecard_svg(ctx: Any, *, filename: str, gate_id: str, heading: str,
                       subtitle: str, metrics: Sequence[tuple[str, str, bool]],
                       passed: bool) -> str:
    w, h = 520, 150
    rows = []
    for i, (label, val, ok) in enumerate(metrics):
        ry = 62.0 + i * 24.0
        col = _GREEN if ok else _RUST
        rows.extend([
            f'  <line x1="24" y1="{ry + 7:.1f}" x2="{w - 24}" y2="{ry + 7:.1f}" stroke="{_GRID}" stroke-width="0.7"/>',
            f'  <text x="28" y="{ry:.1f}" fill="{_INK}" font-size="10.5">{_e(label)}</text>',
            f'  <text x="{w - 110}" y="{ry:.1f}" fill="{_INK}" font-size="10.5" font-weight="600" text-anchor="end">{_e(val)}</text>',
            f'  <text x="{w - 30}" y="{ry:.1f}" fill="{col}" font-size="10" font-weight="700" text-anchor="end">{"OK" if ok else "FAIL"}</text>',
        ])
    svg = "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="24" y="24" fill="{_INK}" font-size="12" font-weight="600">{_e(gate_id)} — {_e(heading)}</text>',
        f'  <text x="24" y="40" fill="{_MUTED}" font-size="10">{_e(subtitle)}</text>',
        f'  <line x1="24" y1="47" x2="{w - 24}" y2="47" stroke="{_INK}" stroke-width="1.2"/>',
        *rows,
        "</svg>\n",
    ])
    return _write_svg(ctx, filename, svg)
