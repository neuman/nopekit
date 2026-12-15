# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for fluids-analytic gates (pure stdlib)."""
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
_BLUE = "#0369a1"

_SEG_PALETTE = (_NAVY, _OCHRE, _BLUE, _GREEN, _RUST)


def _e(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    av = abs(v)
    if av >= 1e4 or av < 0.01:
        return f"{v:.1e}"
    if av >= 10:
        return f"{v:.0f}"
    return f"{v:.2g}"


def _axes(title: str, xlabel: str, ylabel: str,
          xlo: float, xhi: float, ylo: float, yhi: float,
          body: str, *, w: int = 520, h: int = 260,
          y_labels: Sequence[tuple[float, str]] | None = None,
          x_ticks: int = 5) -> str:
    ml, mr, mt, mb = 64.0, 20.0, 34.0, 46.0
    pw, ph = w - ml - mr, h - mt - mb
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="21" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
    ]
    if x_ticks > 0:
        for k in range(x_ticks + 1):
            t = k / float(x_ticks)
            gx = ml + t * pw
            xv = xlo + t * (xhi - xlo)
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{_e(_fmt(xv))}</text>')
    if y_labels is not None:
        for t, lbl in y_labels:
            gy = mt + ph - t * ph
            lines.append(f'  <line x1="{ml:.1f}" y1="{gy:.1f}" x2="{ml + pw:.1f}" y2="{gy:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{ml - 4:.1f}" y1="{gy:.1f}" x2="{ml:.1f}" y2="{gy:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{ml - 7:.1f}" y="{gy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(lbl)}</text>')
    else:
        for k in range(5):
            t = k / 4.0
            gy = mt + ph - t * ph
            yv = ylo + t * (yhi - ylo)
            lines.append(f'  <line x1="{ml:.1f}" y1="{gy:.1f}" x2="{ml + pw:.1f}" y2="{gy:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{ml - 4:.1f}" y1="{gy:.1f}" x2="{ml:.1f}" y2="{gy:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{ml - 7:.1f}" y="{gy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(_fmt(yv))}</text>')
    lines.append(body)
    lines.extend([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">{_e(xlabel)}</text>',
        f'  <text x="15" y="{mt + ph / 2:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle" '
        f'transform="rotate(-90 15 {mt + ph / 2:.1f})">{_e(ylabel)}</text>',
        "</svg>\n",
    ])
    return "\n".join(lines)


def _legend(x: float, y: float, items: Sequence[tuple[str, str, str]]) -> str:
    h = 10 + 15 * len(items)
    w = max(145.0, max(len(lbl) * 5.5 + 34.0 for _, _, lbl in items))
    out = [f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#ffffff" fill-opacity="0.92" stroke="#9ca3af" stroke-width="0.8"/>']
    for i, (kind, col, lbl) in enumerate(items):
        ry = y + 12.0 + i * 15.0
        if kind == "band":
            out.append(f'  <rect x="{x + 8:.1f}" y="{ry - 6:.1f}" width="16" height="8" fill="{col}" fill-opacity="0.25" stroke="{col}" stroke-width="0.6"/>')
        elif kind == "dash":
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8" stroke-dasharray="4 2"/>')
        elif kind == "dot":
            out.append(f'  <circle cx="{x + 16:.1f}" cy="{ry - 2:.1f}" r="3.5" fill="{col}"/>')
        else:
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8"/>')
        out.append(f'  <text x="{x + 30:.1f}" y="{ry + 1:.1f}" fill="{_INK}" font-size="9">{_e(lbl)}</text>')
    return "\n".join(out)


def _write(ctx: Any, name: str, svg: str) -> str:
    path = ctx.out_path("fluids-analytic", name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def hull_svg(ctx: Any, *, filename: str, gate_id: str, title: str, subtitle: str,
             depth: float, draft: float, freeboard: float,
             metric_label: str, metric_val: str, limit_text: str, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    ymax = max(depth, draft, 0.05) * 1.2

    def y_of(z: float) -> float:
        return mt + ph - max(0.0, min(1.0, z / ymax)) * ph

    wl_y = y_of(draft)
    deck_y = y_of(depth)
    keel_y = y_of(0.0)
    hx0, hx1 = ml + 44.0, ml + 224.0
    hull_pts = f"{hx0:.1f},{deck_y:.1f} {hx1:.1f},{deck_y:.1f} {hx1 - 24:.1f},{keel_y:.1f} {hx0 + 24:.1f},{keel_y:.1f}"
    stroke_col = _NAVY if ok else _RUST
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{wl_y:.1f}" width="{pw:.1f}" height="{max(0.0, keel_y - wl_y):.1f}" fill="{_BLUE}" fill-opacity="0.14"/>',
        f'  <line x1="{ml:.1f}" y1="{wl_y:.1f}" x2="{ml + pw:.1f}" y2="{wl_y:.1f}" stroke="{_BLUE}" stroke-dasharray="5 3" stroke-width="1.4"/>',
        f'  <polygon points="{hull_pts}" fill="{stroke_col}" fill-opacity="0.14" stroke="{stroke_col}" stroke-width="2.0"/>',
        # Dimension ticks for draft T and freeboard F
        f'  <line x1="{hx1 + 16:.1f}" y1="{wl_y:.1f}" x2="{hx1 + 16:.1f}" y2="{keel_y:.1f}" stroke="{_INK}" stroke-width="1.0"/>',
        f'  <text x="{hx1 + 22:.1f}" y="{(wl_y + keel_y) / 2 + 3:.1f}" fill="{_INK}" font-size="9">T = {draft:.3f} m</text>',
        f'  <line x1="{hx1 + 16:.1f}" y1="{deck_y:.1f}" x2="{hx1 + 16:.1f}" y2="{wl_y:.1f}" stroke="{_MUTED}" stroke-width="1.0"/>',
        f'  <text x="{hx1 + 22:.1f}" y="{(deck_y + wl_y) / 2 + 3:.1f}" fill="{_MUTED}" font-size="9">F = {freeboard:.3f} m</text>',
        _legend(ml + pw - 160, mt + 8, [
            ("line", stroke_col, f"{metric_label}: {metric_val}"),
            ("dash", _BLUE, limit_text[:28]),
        ]),
    ])
    svg = _axes(
        f"{gate_id}: {subtitle}",
        "Hull transverse cross-section (schematic)", "Elevation above keel z (m)",
        0.0, 1.0, 0.0, ymax, body, x_ticks=0,
    )
    return _write(ctx, filename, svg)


def stability_svg(ctx: Any, *, filename: str, gate_id: str, gm: float, bm: float,
                  heel_deg: float, gz: float, limit: float, unit: str, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    max_phi = max(30.0, heel_deg + 5.0)
    vals = []
    for i in range(61):
        ang = max_phi * (i / 60.0)
        rad = math.radians(ang)
        v = (gm + 0.5 * bm * (math.tan(rad) ** 2)) * math.sin(rad)
        vals.append((ang, v))
    v_min = min([v for _, v in vals] + [0.0, gz])
    v_max = max([v for _, v in vals] + [limit, gz, 0.05]) * 1.18
    ylo = min(0.0, v_min * 1.15)
    yhi = max(v_max, ylo + 0.05)

    def x_of(ang: float) -> float:
        return ml + max(0.0, min(1.0, ang / max_phi)) * pw

    def y_of(v: float) -> float:
        return mt + ph - max(0.0, min(1.0, (v - ylo) / (yhi - ylo))) * ph

    pts = [f"{x_of(ang):.1f},{y_of(v):.1f}" for ang, v in vals]
    is_gm = gate_id.endswith("metacentric")
    # Initial tangent line GM * rad
    tan_pts = [f"{x_of(ang):.1f},{y_of(gm * math.radians(ang)):.1f}" for ang in (0.0, min(20.0, max_phi))]
    limit_el = (
        f'  <line x1="{ml:.1f}" y1="{y_of(limit):.1f}" x2="{ml + pw:.1f}" y2="{y_of(limit):.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.3"/>'
        if not is_gm else ""
    )
    leg_items = [
        ("line", _NAVY, f"GZ(phi), GM={gm:.3f} m"),
        ("dash", _OCHRE, "initial tangent GM·phi"),
        ("dot", _GREEN if ok else _RUST, f"GZ @ {heel_deg:.0f} deg = {gz:.4f} {unit}"),
    ]
    if not is_gm:
        leg_items.append(("dash", _RUST, f"limit >= {limit:.4f} {unit}"))
    body = "\n".join([
        f'  <line x1="{ml:.1f}" y1="{y_of(0.0):.1f}" x2="{ml + pw:.1f}" y2="{y_of(0.0):.1f}" stroke="{_MUTED}" stroke-width="0.9"/>',
        limit_el,
        f'  <polyline points="{" ".join(tan_pts)}" fill="none" stroke="{_OCHRE}" stroke-dasharray="4 3" stroke-width="1.3"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="2.0"/>',
        f'  <circle cx="{x_of(heel_deg):.1f}" cy="{y_of(gz):.1f}" r="4.5" fill="{_GREEN if ok else _RUST}" stroke="#ffffff" stroke-width="1.2"/>',
        _legend(ml + 8, mt + 8, leg_items),
    ])
    svg = _axes(
        f"{gate_id}: GM={gm:.3f} m, GZ={gz:.4f} m @ {heel_deg:.1f} deg (limit >= {limit:.4f} {unit})",
        "Heel angle phi (deg)", f"Righting arm GZ ({unit})",
        0.0, max_phi, ylo, yhi, body,
    )
    return _write(ctx, filename, svg)


def flow_bar_svg(ctx: Any, *, filename: str, gate_id: str, title: str, subtitle: str,
                 segments: list[tuple[str, float, str]], total: float, limit: float | None,
                 unit: str, re_val: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xhi = max(total, limit or 0.0, 1e-9) * 1.25

    def x_of(v: float) -> float:
        return ml + max(0.0, min(1.0, v / xhi)) * pw

    rects = []
    leg_items = []
    cur = 0.0
    for idx, (lbl, val, _orig_col) in enumerate(segments):
        scol = _SEG_PALETTE[idx % len(_SEG_PALETTE)]
        x0, x1 = x_of(cur), x_of(cur + max(0.0, val))
        if x1 - x0 > 0.5:
            rects.append(f'  <rect x="{x0:.1f}" y="{mt + 68:.1f}" width="{x1 - x0:.1f}" height="42" fill="{scol}" fill-opacity="0.80" stroke="#ffffff" stroke-width="0.6"/>')
        cur += max(0.0, val)
        leg_items.append(("band", scol, f"{lbl}: {val:.3g} {unit}"))

    lim_el = ""
    if limit is not None and limit > 0:
        lx = x_of(limit)
        lim_el = (
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>\n'
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>'
        )
        leg_items.append(("dash", _RUST, f"limit {limit:.3g} {unit}"))

    body = "\n".join([
        lim_el,
        *rects,
        f'  <text x="{x_of(total) + 6:.1f}" y="{mt + 93:.1f}" fill="{_INK}" font-size="10" font-weight="600">{total:.3g} {_e(unit)}</text>',
        f'  <text x="{ml + 8:.1f}" y="{mt + ph - 10:.1f}" fill="{_MUTED}" font-size="9">Reynolds number Re = {re_val:.2e}</text>',
        _legend(ml + pw - 185, mt + 8, leg_items),
    ])
    svg = _axes(
        f"{gate_id}: {title} ({total:.3g} {unit}, Re={re_val:.2e})",
        f"{title} ({unit})", "Breakdown",
        0.0, xhi, 0.0, 1.0, body, y_labels=[(0.5, "Total")],
    )
    return _write(ctx, filename, svg)
