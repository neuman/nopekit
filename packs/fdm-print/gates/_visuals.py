# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for fdm-print gates (pure stdlib)."""
from __future__ import annotations

import html
import math
from typing import Any, Sequence

_PAPER = "#ffffff"
_INK = "#111827"
_MUTED = "#4b5563"
_GRID = "#d1d5db"
_NAVY = "#1e3a5f"
_RUST = "#b91c1c"
_OCHRE = "#b45309"
_GREEN = "#15803d"


def _e(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v: float) -> str:
    if abs(v) < 1e-12:
        return "0"
    if abs(v) >= 100 or abs(v) == int(v):
        return f"{v:.0f}"
    return f"{v:.2g}"


def _write(ctx: Any, filename: str, content: str) -> str:
    path = ctx.out_path(filename)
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


def bed_fit_svg(ctx: Any, *, fx: float, fy: float, fz: float,
                bed_x: float, bed_y: float, bed_z: float, brim: float,
                usable_x: float, usable_y: float, util: float,
                how: str, passed: bool) -> str:
    px, py = (fy, fx) if "rotat" in how.lower() else (fx, fy)
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xhi = max(bed_x, px, 1.0) * 1.08
    yhi = max(bed_y, py, 1.0) * 1.08
    sc = min(pw / xhi, ph / yhi)
    bx, by = ml, mt + ph - bed_y * sc
    bw, bh = bed_x * sc, bed_y * sc
    uw, uh = max(0.0, usable_x * sc), max(0.0, usable_y * sc)
    ux, uy = bx + (bw - uw) / 2.0, by + (bh - uh) / 2.0
    rw, rh = px * sc, py * sc
    rx, ry = bx + (bw - rw) / 2.0, by + (bh - rh) / 2.0
    col = _NAVY if passed else _RUST
    body = "\n".join([
        f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="#f8fafc" stroke="{_INK}" stroke-width="1.1"/>',
        f'  <rect x="{ux:.1f}" y="{uy:.1f}" width="{uw:.1f}" height="{uh:.1f}" fill="{_GREEN}" fill-opacity="0.10" stroke="{_GREEN}" stroke-dasharray="4 3" stroke-width="1.1"/>',
        f'  <rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" fill="{col}" fill-opacity="0.28" stroke="{col}" stroke-width="1.6"/>',
        f'  <text x="{ml + pw - 8:.1f}" y="{mt + 18:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">Part: {px:.0f}x{py:.0f}x{fz:.0f} mm ({how})</text>',
        f'  <text x="{ml + pw - 8:.1f}" y="{mt + 32:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="end">Usable: {usable_x:.0f}x{usable_y:.0f}x{bed_z:.0f} mm (brim {brim:.1f} mm)</text>',
        f'  <text x="{ml + pw - 8:.1f}" y="{mt + 46:.1f}" fill="{col}" font-size="9.5" font-weight="600" text-anchor="end">Peak utilisation: {util:.2f} (limit &lt;= 1.00)</text>',
    ])
    svg = _frame(
        f"fdm.bed_fit: XY footprint on {bed_x:.0f}x{bed_y:.0f} mm bed (Z {fz:.0f}/{bed_z:.0f} mm)",
        "Bed X (mm)", "Bed Y (mm)", 0.0, xhi, 0.0, yhi, body,
    )
    return _write(ctx, "fdm-bed-fit.svg", svg)


def min_wall_svg(ctx: Any, *, thin: float, limit: float, bead: float,
                 perims: float, nozzle: float, passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xhi = max(thin, limit, bead * 4.0, 0.5) * 1.25
    sc = pw / xhi
    col = _NAVY if passed else _RUST
    lx = ml + limit * sc
    wx = ml + thin * sc
    beads = []
    n_b = max(1, min(18, int(math.floor(thin / bead + 1e-6)) if bead > 0 else 1))
    for i in range(n_b):
        bx = ml + i * bead * sc
        beads.append(f'  <rect x="{bx + 0.8:.1f}" y="{mt + 58:.1f}" width="{max(2.0, bead * sc - 1.6):.1f}" height="64" rx="5" fill="{col}" fill-opacity="0.26" stroke="{col}" stroke-width="1.1"/>')
    body = "\n".join([
        f'  <rect x="{lx:.1f}" y="{mt:.1f}" width="{max(0.0, ml + pw - lx):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
        *beads,
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <text x="{lx + 5:.1f}" y="{mt + 16:.1f}" fill="{_RUST}" font-size="9.5">min {limit:.2f} mm</text>',
        f'  <text x="{wx + 5:.1f}" y="{mt + 94:.1f}" fill="{_INK}" font-size="9.5" font-weight="600">{thin:.2f} mm ({perims:.1f} beads)</text>',
    ])
    svg = _frame(
        f"fdm.min_wall: thinnest wall {thin:.2f} mm vs {limit:.2f} mm min ({nozzle:.2f} mm nozzle)",
        "Wall thickness (mm)", "Cross-section", 0.0, xhi, 0.0, 1.0, body,
        y_labels=[(0.5, f"{bead:.2f} mm/bead")],
    )
    return _write(ctx, "fdm-min-wall.svg", svg)


def layer_alignment_svg(ctx: Any, *, phi: float, limit_deg: float, knock: float,
                        util: float | None, derated: float | None, passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    col = _NAVY if passed else _RUST
    # Directional knockdown factor k(phi) from 0..90 deg
    ratio = (knock - math.cos(math.radians(phi)) ** 2) / max(math.sin(math.radians(phi)) ** 2, 1e-6) if phi > 1.0 else 0.5
    ratio = max(0.2, min(1.0, ratio))
    pts = []
    for i in range(46):
        ang = 90.0 * (i / 45.0)
        rad = math.radians(ang)
        kv = math.cos(rad) ** 2 + ratio * (math.sin(rad) ** 2)
        pts.append(f"{ml + (ang / 90.0) * pw:.1f},{mt + ph - kv * ph:.1f}")
    px = ml + (max(0.0, min(90.0, phi)) / 90.0) * pw
    py = mt + ph - max(0.0, min(1.0, knock)) * ph
    lx = ml + (limit_deg / 90.0) * pw
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(0.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="1.9"/>',
        f'  <circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="{col}" stroke="#ffffff" stroke-width="1.2"/>',
        f'  <text x="{px + 7:.1f}" y="{py - 5:.1f}" fill="{_INK}" font-size="9.5">phi={phi:.0f}°, k={knock:.2f}x</text>',
    ])
    sub = f"fdm.layer_alignment: load at {phi:.0f}° to layers (knockdown {knock:.2f}x" + (f", derated util {derated:.2f}" if derated is not None else "") + ")"
    return _write(ctx, "fdm-layer-alignment.svg", _frame(sub, "Load angle to layer plane (deg)", "Strength retention", 0.0, 90.0, 0.0, 1.0, body))


def print_time_svg(ctx: Any, *, hours: float, limit_h: float, mass_g: float,
                   limit_g: float, infill: float, layer_h: float, speed: float,
                   passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    tf = hours / limit_h if limit_h > 0 else 1.5
    mf = mass_g / limit_g if limit_g > 0 else 1.5
    xhi = max(1.2, tf * 1.15, mf * 1.15) * 100.0
    sc = pw / xhi
    lx = ml + 100.0 * sc
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(0.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
        f'  <rect x="{ml:.1f}" y="{mt + 34:.1f}" width="{min(pw, tf * 100.0 * sc):.1f}" height="34" fill="{_NAVY if tf <= 1.0 else _RUST}" fill-opacity="0.78"/>',
        f'  <text x="{ml + min(pw - 90, tf * 100.0 * sc) + 6:.1f}" y="{mt + 55:.1f}" fill="{_INK}" font-size="9.5">{hours:.1f} h / {limit_h:.0f} h</text>',
        f'  <rect x="{ml:.1f}" y="{mt + 104:.1f}" width="{min(pw, mf * 100.0 * sc):.1f}" height="34" fill="{_OCHRE if mf <= 1.0 else _RUST}" fill-opacity="0.78"/>',
        f'  <text x="{ml + min(pw - 90, mf * 100.0 * sc) + 6:.1f}" y="{mt + 125:.1f}" fill="{_INK}" font-size="9.5">{mass_g:.0f} g / {limit_g:.0f} g</text>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
    ])
    svg = _frame(
        f"fdm.print_time_est: {hours:.1f} h, {mass_g:.0f} g ({layer_h:.2f} mm layers, {infill * 100:.0f}% infill)",
        "Budget utilisation (%)", "Resource", 0.0, xhi, 0.0, 1.0, body,
        y_labels=[(0.72, "Time"), (0.33, "Mass")],
    )
    return _write(ctx, "fdm-print-time.svg", svg)


def overhang_svg(ctx: Any, *, mesh: Any, limit_deg: float, allow_frac: float,
                 m: dict, passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    # 18 bins across 0..90 deg (5 deg each) of downward surface area (%)
    bins = [0.0] * 18
    tot = max(float(m.get("total_area", 0.0)), 1e-9)
    try:
        for ang, ar in zip(m.get("angles") or (), m.get("areas") or ()):
            idx = max(0, min(17, int(float(ang) // 5.0)))
            bins[idx] += float(ar) / tot * 100.0
    except Exception:
        pass
    yhi = max(max(bins), allow_frac * 100.0, 1.0) * 1.2
    bw = pw / 18.0
    bars = []
    for i, pct in enumerate(bins):
        bh = (pct / yhi) * ph
        bx = ml + i * bw
        by = mt + ph - bh
        col = _RUST if (i * 5.0 + 2.5) > limit_deg else _NAVY
        bars.append(f'  <rect x="{bx + 1:.1f}" y="{by:.1f}" width="{max(1.0, bw - 2):.1f}" height="{max(0.5, bh):.1f}" fill="{col}" fill-opacity="0.78"/>')
    lx = ml + (max(0.0, min(90.0, limit_deg)) / 90.0) * pw
    body = "\n".join([
        f'  <rect x="{lx:.1f}" y="{mt:.1f}" width="{max(0.0, ml + pw - lx):.1f}" height="{ph:.1f}" fill="{_RUST}" fill-opacity="0.08"/>',
        *bars,
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <text x="{lx + 5:.1f}" y="{mt + 16:.1f}" fill="{_RUST}" font-size="9.5">limit {limit_deg:.0f}° ({m["frac"] * 100:.2f}% past)</text>',
    ])
    svg = _frame(
        f"fdm.overhang: surface area vs overhang angle (worst {m['worst']:.1f}°, allow {allow_frac * 100:.2f}%)",
        "Downward face angle from vertical (deg)", "Surface area (%)", 0.0, 90.0, 0.0, yhi, body,
    )
    return _write(ctx, "fdm-overhang.svg", svg)


def bridge_span_svg(ctx: Any, *, mesh: Any, limit_mm: float, cantilever_mm: float,
                    m: dict, passed: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    worst_span = float(m.get("worst_span", 0.0))
    worst_limit = float(m.get("worst_limit", limit_mm) or limit_mm or 1.0)
    xhi = max(worst_span, worst_limit, limit_mm, 1.0) * 1.25
    sc = pw / xhi
    lx = ml + worst_limit * sc
    sw = worst_span * sc
    col = _NAVY if passed else _RUST
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(0.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>',
        f'  <rect x="{ml:.1f}" y="{mt + 64:.1f}" width="{max(2.0, sw):.1f}" height="44" fill="{col}" fill-opacity="0.78"/>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <text x="{ml + sw + 6:.1f}" y="{mt + 90:.1f}" fill="{_INK}" font-size="10" font-weight="600">{worst_span:.1f} mm ({_e(m.get("worst_note", "bridge"))})</text>',
        f'  <text x="{lx + 5:.1f}" y="{mt + 18:.1f}" fill="{_RUST}" font-size="9.5">limit {worst_limit:.1f} mm</text>',
    ])
    svg = _frame(
        f"fdm.bridge_span: worst unsupported span {worst_span:.1f} mm ({m.get('n_regions', 0)} ceiling region(s))",
        "Unsupported span (mm)", "Worst span", 0.0, xhi, 0.0, 1.0, body,
        y_labels=[(0.5, "Ceiling")],
    )
    return _write(ctx, "fdm-bridge-span.svg", svg)
