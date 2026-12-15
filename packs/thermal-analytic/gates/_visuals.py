# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for thermal-analytic gates (pure stdlib)."""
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
          y_labels: Sequence[tuple[float, str]] | None = None) -> str:
    ml, mr, mt, mb = 64.0, 20.0, 34.0, 46.0
    pw, ph = w - ml - mr, h - mt - mb
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="21" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
    ]
    for k in range(6):
        t = k / 5.0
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
            out.append(f'  <rect x="{x + 8:.1f}" y="{ry - 6:.1f}" width="16" height="8" fill="{col}" fill-opacity="0.22" stroke="{col}" stroke-width="0.6"/>')
        elif kind == "dash":
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8" stroke-dasharray="4 2"/>')
        elif kind == "dot":
            out.append(f'  <circle cx="{x + 16:.1f}" cy="{ry - 2:.1f}" r="3.5" fill="{col}"/>')
        else:
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8"/>')
        out.append(f'  <text x="{x + 30:.1f}" y="{ry + 1:.1f}" fill="{_INK}" font-size="9">{_e(lbl)}</text>')
    return "\n".join(out)


def _write(ctx: Any, filename: str, svg: str) -> str:
    path = ctx.out_path("thermal-analytic", filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def thermal_bar_svg(ctx: Any, *, filename: str, gate_id: str, title: str, subtitle: str,
                    measured: float, limit: float, unit: str, comparator: str,
                    extra: str, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xhi = max(abs(measured), abs(limit), 1e-9) * 1.28

    def x_of(v: float) -> float:
        return ml + max(0.0, min(1.0, v / xhi)) * pw

    lx = x_of(max(0.0, limit))
    mx = x_of(max(0.0, measured))
    is_ge = ">" in comparator
    band_x = lx if is_ge else ml
    band_w = (ml + pw - lx) if is_ge else (lx - ml)
    body = "\n".join([
        f'  <rect x="{band_x:.1f}" y="{mt:.1f}" width="{max(1.0, band_w):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <rect x="{ml:.1f}" y="{mt + 66:.1f}" width="{max(2.0, mx - ml):.1f}" height="44" fill="{_NAVY if ok else _RUST}" fill-opacity="0.78"/>',
        f'  <text x="{mx + 6:.1f}" y="{mt + 92:.1f}" fill="{_INK}" font-size="10" font-weight="600">{measured:.3g} {_e(unit)}</text>',
        f'  <text x="{ml + 8:.1f}" y="{mt + ph - 10:.1f}" fill="{_MUTED}" font-size="9">{_e(extra[:68])}</text>',
        _legend(ml + pw - 180, mt + 8, [
            ("band", _GREEN, f"acceptable {comparator} {limit:.3g} {unit}"),
            ("dash", _RUST, "acceptance limit"),
        ]),
    ])
    xlabel = f"{title} ({unit})" if unit else title
    svg = _axes(
        f"{gate_id}: {measured:.3g} {unit} vs {comparator} {limit:.3g} {unit}".strip(),
        xlabel, "Check", 0.0, xhi, 0.0, 1.0, body, y_labels=[(0.5, "Measured")],
    )
    return _write(ctx, filename, svg)


def transient_svg(ctx: Any, *, tau: float, bi: float, bi_limit: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0

    def x_of(tn: float) -> float:
        return ml + max(0.0, min(1.0, tn / 4.0)) * pw

    def y_of(yn: float) -> float:
        return mt + ph - max(0.0, min(1.0, yn)) * ph

    pts = [f"{x_of(4.0 * i / 60.0):.1f},{y_of(1.0 - math.exp(-4.0 * i / 60.0)):.1f}" for i in range(61)]
    x1, y1 = x_of(1.0), y_of(1.0 - math.exp(-1.0))
    body = "\n".join([
        f'  <line x1="{ml:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="{_MUTED}" stroke-dasharray="3 2" stroke-width="1.0"/>',
        f'  <line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{mt + ph:.1f}" stroke="{_MUTED}" stroke-dasharray="3 2" stroke-width="1.0"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="2.0"/>',
        f'  <circle cx="{x1:.1f}" cy="{y1:.1f}" r="4.5" fill="{_GREEN if ok else _RUST}" stroke="#ffffff" stroke-width="1.2"/>',
        f'  <text x="{x1 + 8:.1f}" y="{y1 + 14:.1f}" fill="{_INK}" font-size="9">t = 1 tau = {tau:.0f} s (63.2%)</text>',
        _legend(ml + pw - 190, mt + ph - 54, [
            ("line", _NAVY, "1 - exp(-t / tau)"),
            ("dot", _GREEN if ok else _RUST, f"Bi = {bi:.4f} (limit <= {bi_limit:g})"),
        ]),
    ])
    svg = _axes(
        f"thermal.time_constant: tau = {tau:.0f} s, Bi = {bi:.4f} (lumped limit <= {bi_limit:g})",
        "Dimensionless time t / tau", "Normalized response (T - T0)/(Tinf - T0)",
        0.0, 4.0, 0.0, 1.0, body,
    )
    return _write(ctx, "thermal-time-constant.svg", svg)


def collector_curve_svg(ctx: Any, *, g: float, area: float, f_r: float, ta: float, u_l: float,
                        dt_op: float, q_op: float, q_min: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    dt_max = max(dt_op * 1.5, (ta * g / max(u_l, 1e-6)), 60.0)
    q0 = max(f_r * area * ta * g, q_min, q_op, 1.0)
    yhi = q0 * 1.15

    def x_of(dt: float) -> float:
        return ml + max(0.0, min(1.0, dt / dt_max)) * pw

    def y_of(q: float) -> float:
        return mt + ph - max(0.0, min(1.0, q / yhi)) * ph

    pts = []
    for i in range(41):
        dt = dt_max * (i / 40.0)
        q = max(0.0, f_r * area * (ta * g - u_l * dt))
        pts.append(f"{x_of(dt):.1f},{y_of(q):.1f}")

    ly = y_of(q_min)
    ox, oy = x_of(dt_op), y_of(max(0.0, q_op))
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{max(1.0, ly - mt):.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
        f'  <line x1="{ml:.1f}" y1="{ly:.1f}" x2="{ml + pw:.1f}" y2="{ly:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="2.0"/>',
        f'  <circle cx="{ox:.1f}" cy="{oy:.1f}" r="4.5" fill="{_GREEN if ok else _RUST}" stroke="#ffffff" stroke-width="1.2"/>',
        _legend(ml + pw - 190, mt + 8, [
            ("line", _NAVY, f"Hottel-Whillier (G={g:.0f} W/m2)"),
            ("dot", _GREEN if ok else _RUST, f"op: {q_op:.0f} W @ dT={dt_op:.0f} K"),
            ("dash", _RUST, f"min required {q_min:.0f} W"),
        ]),
    ])
    svg = _axes(
        f"solar.collector_output: {q_op:.0f} W vs {q_min:.0f} W min (A={area:.2f} m2)",
        "Fluid-to-ambient temperature difference dT (K)", "Useful thermal power Q_u (W)",
        0.0, dt_max, 0.0, yhi, body,
    )
    return _write(ctx, "solar-collector-output.svg", svg)


def skin_states_svg(ctx: Any, *, rows: Sequence[dict], ambient_c: float,
                    limit_c: float, ok: bool) -> str | None:
    try:
        w = 520
        n = max(1, len(rows))
        ml, mr, mt, mb = 118.0, 56.0, 36.0, 46.0
        ph = max(130.0, n * 32.0)
        h = int(mt + ph + mb)
        pw = w - ml - mr
        xlo = max(0.0, min(ambient_c - 5.0, 15.0))
        xhi = max([float(r["t_s_c"]) for r in rows] + [limit_c, ambient_c + 10.0]) * 1.12

        def x_of(tc: float) -> float:
            return ml + max(0.0, min(1.0, (tc - xlo) / (xhi - xlo))) * pw

        lx = x_of(limit_c)
        ax = x_of(ambient_c)
        lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
            f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
            f'  <text x="{w / 2:.1f}" y="22" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">'
            f'thermal.skin_temperature: Average shell temperature by power state (limit &lt;= {limit_c:g} degC)</text>',
        ]
        for k in range(6):
            t = k / 5.0
            gx = ml + t * pw
            xv = xlo + t * (xhi - xlo)
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{xv:.0f}</text>')
        lines.append(f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.11"/>')
        lines.append(f'  <line x1="{ax:.1f}" y1="{mt:.1f}" x2="{ax:.1f}" y2="{mt + ph:.1f}" stroke="{_MUTED}" stroke-dasharray="3 2" stroke-width="1.0"/>')
        step = ph / n
        bh = min(18.0, step * 0.56)
        for idx, r in enumerate(rows):
            cy = mt + (idx + 0.5) * step
            tc = float(r["t_s_c"])
            pwr = float(r["power_w"])
            col = _RUST if tc > limit_c else _NAVY
            bx = x_of(tc)
            lines.append(f'  <text x="{ml - 8:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(str(r["state"])[:16])}</text>')
            lines.append(f'  <rect x="{ax:.1f}" y="{cy - bh / 2:.1f}" width="{max(2.0, bx - ax):.1f}" height="{bh:.1f}" fill="{col}" fill-opacity="0.82"/>')
            lines.append(f'  <text x="{bx + 5:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9">{tc:.1f} C ({pwr:.2f} W)</text>')
        lines.extend([
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
            f'  <text x="{ax + 4:.1f}" y="{mt + 12:.1f}" fill="{_MUTED}" font-size="8.5">T_amb={ambient_c:g} C</text>',
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
            f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">Steady-state average uncovered shell temperature (degC)</text>',
            "</svg>\n",
        ])
        return _write(ctx, "thermal-skin-temperature.svg", "\n".join(lines))
    except Exception:
        return None
