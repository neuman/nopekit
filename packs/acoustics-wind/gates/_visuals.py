# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for acoustics-wind gates (pure stdlib)."""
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
    if av >= 1000 or av < 0.01:
        return f"{v:.1e}"
    if av >= 10:
        return f"{v:.0f}"
    return f"{v:.2g}"


def _axes(title: str, xlabel: str, ylabel: str,
          xlo: float, xhi: float, ylo: float, yhi: float,
          body: str, *, w: int = 520, h: int = 260,
          y_log_labels: Sequence[tuple[float, str]] | None = None) -> str:
    ml, mr, mt, mb = 64.0, 20.0, 34.0, 46.0
    pw, ph = w - ml - mr, h - mt - mb
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="21" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
    ]
    # Grid & X ticks (5)
    for k in range(6):
        t = k / 5.0
        gx = ml + t * pw
        xv = xlo + t * (xhi - xlo)
        lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
        lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
        lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{_e(_fmt(xv))}</text>')
    # Grid & Y ticks
    if y_log_labels:
        for t, lbl in y_log_labels:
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
    w = max(135.0, max(len(lbl) * 5.6 + 34.0 for _, _, lbl in items))
    out = [f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#ffffff" fill-opacity="0.92" stroke="#9ca3af" stroke-width="0.8"/>']
    for i, (kind, col, lbl) in enumerate(items):
        ry = y + 12.0 + i * 15.0
        if kind == "band":
            out.append(f'  <rect x="{x + 8:.1f}" y="{ry - 6:.1f}" width="16" height="8" fill="{col}" fill-opacity="0.22" stroke="{col}" stroke-width="0.6"/>')
        elif kind == "dash":
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8" stroke-dasharray="4 2"/>')
        else:
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8"/>')
        out.append(f'  <text x="{x + 30:.1f}" y="{ry + 1:.1f}" fill="{_INK}" font-size="9">{_e(lbl)}</text>')
    return "\n".join(out)


def _write(ctx: Any, filename: str, svg: str) -> str:
    path = ctx.out_path("acoustics-wind", filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def pitch_spectrum_svg(ctx: Any, *, f_pred: float, f_target: float, f_lo: float, f_hi: float,
                       vol_cm3: float, win_mm2: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xlo = max(50.0, min(f_lo, f_pred) * 0.65)
    xhi = max(f_hi, f_pred) * 1.45
    # Helmholtz lumped impedance |Z(f)| / Z_scale = sqrt((f/f0 - f0/f)^2 + (1/Q)^2) on log scale (-1.5 .. 0.6)
    Q = 22.0
    ylo_l, yhi_l = -1.5, 0.7

    def x_of(f: float) -> float:
        return ml + max(0.0, min(1.0, (f - xlo) / (xhi - xlo))) * pw

    def y_of(logv: float) -> float:
        t = max(0.0, min(1.0, (logv - ylo_l) / (yhi_l - ylo_l)))
        return mt + ph - t * ph

    pts = []
    for i in range(121):
        f = xlo + (xhi - xlo) * (i / 120.0)
        z = math.sqrt((f / f_pred - f_pred / f) ** 2 + (1.0 / Q) ** 2)
        pts.append(f"{x_of(f):.1f},{y_of(math.log10(max(z, 1e-3))):.1f}")

    bx0, bx1 = x_of(f_lo), x_of(f_hi)
    body = "\n".join([
        f'  <rect x="{bx0:.1f}" y="{mt:.1f}" width="{max(2.0, bx1 - bx0):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.18"/>',
        f'  <line x1="{x_of(f_pred):.1f}" y1="{mt:.1f}" x2="{x_of(f_pred):.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-width="1.3"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="1.8"/>',
        _legend(ml + pw - 165, mt + 8, [
            ("line", _NAVY, "|Z(f)|/Z0 (Helmholtz)"),
            ("line", _RUST, f"predicted {f_pred:.1f} Hz"),
            ("band", _GREEN, f"target {f_lo:.0f}-{f_hi:.0f} Hz"),
        ]),
    ])
    y_lbls = [((v - ylo_l) / (yhi_l - ylo_l), lbl) for v, lbl in ((-1.0, "0.1"), (0.0, "1"), (0.5, "3.2"))]
    svg = _axes(
        f"Helmholtz cavity impedance (V={vol_cm3:.0f} cm³, A={win_mm2:.0f} mm²) -> {f_pred:.1f} Hz",
        "Frequency (Hz)", "Normalized |Z(f)| / Z0", xlo, xhi, 0.0, 1.0, body, y_log_labels=y_lbls,
    )
    return _write(ctx, "acoustics-helmholtz-pitch.svg", svg)


def duet_interval_svg(ctx: Any, *, f_low: float, f_high: float, interval_st: float,
                      st_lo: float, st_hi: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xlo = max(50.0, min(f_low, f_high) * 0.7)
    xhi = max(f_low, f_high) * 1.35
    Q = 22.0
    ylo_l, yhi_l = -1.5, 0.7

    def x_of(f: float) -> float:
        return ml + max(0.0, min(1.0, (f - xlo) / (xhi - xlo))) * pw

    def y_of(logv: float) -> float:
        t = max(0.0, min(1.0, (logv - ylo_l) / (yhi_l - ylo_l)))
        return mt + ph - t * ph

    def curve(f0: float) -> str:
        return " ".join(
            f"{x_of(xlo + (xhi - xlo) * (i / 120.0)):.1f},"
            f"{y_of(math.log10(max(math.sqrt(((xlo + (xhi - xlo) * (i / 120.0)) / f0 - f0 / (xlo + (xhi - xlo) * (i / 120.0))) ** 2 + (1.0 / Q) ** 2), 1e-3))):.1f}"
            for i in range(121)
        )

    x1, x2 = x_of(f_low), x_of(f_high)
    band_lo = x_of(f_low * (2.0 ** (st_lo / 12.0)))
    band_hi = x_of(f_low * (2.0 ** (st_hi / 12.0)))
    body = "\n".join([
        f'  <rect x="{band_lo:.1f}" y="{mt:.1f}" width="{max(2.0, band_hi - band_lo):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.18"/>',
        f'  <line x1="{x1:.1f}" y1="{mt:.1f}" x2="{x1:.1f}" y2="{mt + ph:.1f}" stroke="{_NAVY}" stroke-width="1.0" stroke-opacity="0.5"/>',
        f'  <line x1="{x2:.1f}" y1="{mt:.1f}" x2="{x2:.1f}" y2="{mt + ph:.1f}" stroke="{_OCHRE}" stroke-width="1.0" stroke-opacity="0.5"/>',
        f'  <polyline points="{curve(f_low)}" fill="none" stroke="{_NAVY}" stroke-width="1.8"/>',
        f'  <polyline points="{curve(f_high)}" fill="none" stroke="{_OCHRE}" stroke-width="1.8" stroke-dasharray="5 3"/>',
        _legend(ml + 8, mt + 8, [
            ("line", _NAVY, f"closed: {f_low:.1f} Hz"),
            ("dash", _OCHRE, f"open: {f_high:.1f} Hz (+{interval_st:.2f} st)"),
            ("band", _GREEN, f"target +{st_lo:.1f}..{st_hi:.1f} st"),
        ]),
    ])
    y_lbls = [((v - ylo_l) / (yhi_l - ylo_l), lbl) for v, lbl in ((-1.0, "0.1"), (0.0, "1"), (0.5, "3.2"))]
    svg = _axes(
        f"Two-note tone-hole shift: {f_low:.1f} Hz -> {f_high:.1f} Hz (+{interval_st:.2f} semitones)",
        "Frequency (Hz)", "Normalized |Z(f)| / Z0", xlo, xhi, 0.0, 1.0, body, y_log_labels=y_lbls,
    )
    return _write(ctx, "acoustics-duet-interval.svg", svg)


def blow_pressure_svg(ctx: Any, *, f_hz: float, cut_up_mm: float, st: float,
                      p_pa: float, p_min: float, p_max: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xlo, xhi = 0.14, 0.28
    rho = 1.20
    p_hi_curve = 0.5 * rho * ((f_hz * cut_up_mm * 1e-3 / xlo) ** 2)
    ylo, yhi = 0.0, max(p_hi_curve, p_max, p_pa) * 1.12

    def x_of(s: float) -> float:
        return ml + max(0.0, min(1.0, (s - xlo) / (xhi - xlo))) * pw

    def y_of(p: float) -> float:
        return mt + ph - max(0.0, min(1.0, (p - ylo) / (yhi - ylo))) * ph

    pts = [
        f"{x_of(xlo + (xhi - xlo) * (i / 60.0)):.1f},"
        f"{y_of(0.5 * rho * ((f_hz * cut_up_mm * 1e-3 / (xlo + (xhi - xlo) * (i / 60.0))) ** 2)):.1f}"
        for i in range(61)
    ]
    by0, by1 = y_of(p_max), y_of(p_min)
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{by0:.1f}" width="{pw:.1f}" height="{max(2.0, by1 - by0):.1f}" fill="{_GREEN}" fill-opacity="0.16"/>',
        f'  <line x1="{ml:.1f}" y1="{by0:.1f}" x2="{ml + pw:.1f}" y2="{by0:.1f}" stroke="{_GREEN}" stroke-dasharray="4 3" stroke-width="1.2"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="1.9"/>',
        f'  <circle cx="{x_of(st):.1f}" cy="{y_of(p_pa):.1f}" r="4.5" fill="{_RUST if not ok else _NAVY}" stroke="#ffffff" stroke-width="1.2"/>',
        _legend(ml + pw - 175, mt + 8, [
            ("line", _NAVY, f"P(St) @ {f_hz:.0f} Hz, h={cut_up_mm:.1f} mm"),
            ("band", _GREEN, f"band {p_min:.0f}..{p_max:.0f} Pa"),
        ]),
    ])
    svg = _axes(
        f"Edge-tone sounding pressure: {p_pa:.1f} Pa at St={st:.2f} (limit {p_min:.0f}..{p_max:.0f} Pa)",
        "Strouhal number St = f·h / u_jet", "Mouth pressure (Pa)", xlo, xhi, ylo, yhi, body,
    )
    return _write(ctx, "acoustics-blow-pressure.svg", svg)


def validity_svg(ctx: Any, *, l_max_mm: float, quarter_wave_mm: float, ratio: float, ok: bool) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    xlo, xhi = 0.0, max(l_max_mm, quarter_wave_mm) * 1.25
    ylo, yhi = 0.0, 1.0

    def x_of(v: float) -> float:
        return ml + max(0.0, min(1.0, v / xhi)) * pw

    lx = x_of(quarter_wave_mm)
    mx = x_of(l_max_mm)
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.14"/>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <rect x="{ml:.1f}" y="{mt + 64:.1f}" width="{max(2.0, mx - ml):.1f}" height="44" fill="{_NAVY if ok else _RUST}" fill-opacity="0.75"/>',
        f'  <text x="{mx + 6:.1f}" y="{mt + 90:.1f}" fill="{_INK}" font-size="10" font-weight="600">{l_max_mm:.1f} mm ({ratio:.2f}x)</text>',
        _legend(ml + pw - 165, mt + 8, [
            ("band", _GREEN, f"compact <= {quarter_wave_mm:.0f} mm"),
            ("dash", _RUST, "lambda/4 boundary"),
        ]),
    ])
    svg = _axes(
        f"Acoustic compactness: L_max={l_max_mm:.1f} mm vs lambda/4={quarter_wave_mm:.1f} mm",
        "Internal cavity dimension (mm)", "Compactness check", xlo, xhi, ylo, yhi, body,
        y_log_labels=[(0.5, "L_max")],
    )
    return _write(ctx, "acoustics-cavity-validity.svg", svg)
