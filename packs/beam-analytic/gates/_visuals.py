# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for beam-analytic gates (pure stdlib)."""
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
          y_labels: Sequence[tuple[float, str]] | None = None,
          invert_y: bool = False) -> str:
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
            gy = mt + t * ph if invert_y else mt + ph - t * ph
            lines.append(f'  <line x1="{ml:.1f}" y1="{gy:.1f}" x2="{ml + pw:.1f}" y2="{gy:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{ml - 4:.1f}" y1="{gy:.1f}" x2="{ml:.1f}" y2="{gy:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{ml - 7:.1f}" y="{gy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(lbl)}</text>')
    else:
        for k in range(5):
            t = k / 4.0
            gy = mt + t * ph if invert_y else mt + ph - t * ph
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
    w = max(140.0, max(len(lbl) * 5.6 + 34.0 for _, _, lbl in items))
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


def _deflection_svg(name: str, p: dict) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    d = max(0.0, float(p.get("deflection_mm", 0.0)))
    L = max(1e-6, float(p.get("span_mm", 100.0) or 100.0))
    case = str(p.get("case") or "cantilever")
    if name == "deflection_ratio":
        ratio = float(p.get("span_over_deflection", 0.0))
        denom = max(1e-6, float(p.get("limit_denominator", 250.0)))
        lim = L / denom
        ok = ratio >= denom
        title = f"beam.deflection_ratio ({case}): L/{ratio:.0f} vs L/{denom:.0f} limit"
        lim_lbl = f"limit L/{denom:.0f} ({lim:.3g} mm)"
    else:
        lim = max(1e-9, float(p.get("limit_mm", 1.0) or 1.0))
        ok = d <= lim
        title = f"beam.deflection ({case}): w_max = {d:.3g} mm vs {lim:.3g} mm limit"
        lim_lbl = f"limit {lim:.3g} mm"

    ymax = max(d, lim, 1e-6) * 1.25
    is_cant = "cantilever" in case

    def x_of(x: float) -> float:
        return ml + max(0.0, min(1.0, x / L)) * pw

    def y_of(w_mm: float) -> float:
        return mt + max(0.0, min(1.0, w_mm / ymax)) * ph

    pts = []
    for i in range(61):
        t = i / 60.0
        shape = 0.5 * (t ** 2) * (3.0 - t) if is_cant else math.sin(math.pi * t)
        pts.append(f"{x_of(L * t):.1f},{y_of(d * shape):.1f}")

    ly = y_of(lim)
    peak_x = x_of(L if is_cant else 0.5 * L)
    peak_y = y_of(d)
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{max(1.0, ly - mt):.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
        f'  <line x1="{ml:.1f}" y1="{ly:.1f}" x2="{ml + pw:.1f}" y2="{ly:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY if ok else _RUST}" stroke-width="2.0"/>',
        f'  <circle cx="{peak_x:.1f}" cy="{peak_y:.1f}" r="4.2" fill="{_NAVY if ok else _RUST}" stroke="#ffffff" stroke-width="1.2"/>',
        _legend(ml + 10, mt + ph - 52, [
            ("line", _NAVY if ok else _RUST, f"w(x), peak {d:.3g} mm"),
            ("dash", _RUST, lim_lbl),
        ]),
    ])
    return _axes(title, "Position along span x (mm)", "Downward deflection w (mm)",
                 0.0, L, 0.0, ymax, body, invert_y=True)


def _stress_svg(name: str, p: dict) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    util = float(p.get("utilisation", 0.0))
    ok = util <= 1.0
    stress = float(p.get("stress_mpa", p.get("shear_stress_mpa", p.get("bearing_stress_mpa", 0.0))))
    allow = max(1e-9, float(p.get("allowable_mpa", 1.0) or 1.0))

    if name == "bending_stress":
        xmax = max(abs(stress), allow) * 1.25
        xlo, xhi = -xmax, xmax

        def x_of(s: float) -> float:
            return ml + max(0.0, min(1.0, (s - xlo) / (xhi - xlo))) * pw

        def y_of(yn: float) -> float:
            return mt + ph - ((yn + 1.0) / 2.0) * ph

        x0 = x_of(0.0)
        poly_t = f"{x0:.1f},{y_of(0.0):.1f} {x_of(stress):.1f},{y_of(1.0):.1f} {x0:.1f},{y_of(1.0):.1f}"
        poly_c = f"{x0:.1f},{y_of(0.0):.1f} {x_of(-stress):.1f},{y_of(-1.0):.1f} {x0:.1f},{y_of(-1.0):.1f}"
        body = "\n".join([
            f'  <rect x="{x_of(-allow):.1f}" y="{mt:.1f}" width="{max(1.0, x_of(allow) - x_of(-allow)):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
            f'  <line x1="{x0:.1f}" y1="{mt:.1f}" x2="{x0:.1f}" y2="{mt + ph:.1f}" stroke="{_MUTED}" stroke-width="0.9"/>',
            f'  <line x1="{ml:.1f}" y1="{y_of(0.0):.1f}" x2="{ml + pw:.1f}" y2="{y_of(0.0):.1f}" stroke="{_MUTED}" stroke-dasharray="3 2" stroke-width="0.9"/>',
            f'  <line x1="{x_of(allow):.1f}" y1="{mt:.1f}" x2="{x_of(allow):.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.3"/>',
            f'  <line x1="{x_of(-allow):.1f}" y1="{mt:.1f}" x2="{x_of(-allow):.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.3"/>',
            f'  <polygon points="{poly_t}" fill="{_NAVY if ok else _RUST}" fill-opacity="0.20"/>',
            f'  <polygon points="{poly_c}" fill="{_OCHRE}" fill-opacity="0.20"/>',
            f'  <line x1="{x_of(-stress):.1f}" y1="{y_of(-1.0):.1f}" x2="{x_of(stress):.1f}" y2="{y_of(1.0):.1f}" stroke="{_NAVY if ok else _RUST}" stroke-width="2.0"/>',
            _legend(ml + 8, mt + 8, [
                ("line", _NAVY if ok else _RUST, f"sigma_max = {stress:.2f} MPa"),
                ("dash", _RUST, f"+/- allowable {allow:.2f} MPa"),
            ]),
        ])
        return _axes(
            f"beam.bending_stress: {stress:.2f} MPa vs {allow:.2f} MPa (util {util:.2f})",
            "Bending stress sigma (MPa)", "Normalized depth y / (h/2)",
            xlo, xhi, -1.0, 1.0, body,
        )

    if name == "shear_stress":
        xhi = max(stress, allow) * 1.25

        def x_of(s: float) -> float:
            return ml + max(0.0, min(1.0, s / xhi)) * pw

        def y_of(yn: float) -> float:
            return mt + ph - ((yn + 1.0) / 2.0) * ph

        pts = []
        for i in range(41):
            yn = -1.0 + 2.0 * (i / 40.0)
            tau = stress * (1.0 - yn * yn)
            pts.append(f"{x_of(tau):.1f},{y_of(yn):.1f}")
        poly = f"{ml:.1f},{y_of(-1.0):.1f} " + " ".join(pts) + f" {ml:.1f},{y_of(1.0):.1f}"
        lx = x_of(allow)
        body = "\n".join([
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.10"/>',
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>',
            f'  <polygon points="{poly}" fill="{_NAVY if ok else _RUST}" fill-opacity="0.18"/>',
            f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY if ok else _RUST}" stroke-width="2.0"/>',
            _legend(ml + pw - 180, mt + 8, [
                ("line", _NAVY if ok else _RUST, f"tau_max = {stress:.2f} MPa"),
                ("dash", _RUST, f"allowable {allow:.2f} MPa"),
            ]),
        ])
        return _axes(
            f"beam.shear_stress: {stress:.2f} MPa vs {allow:.2f} MPa (util {util:.2f})",
            "Transverse shear stress tau (MPa)", "Normalized depth y / (h/2)",
            0.0, xhi, -1.0, 1.0, body,
        )

    # bearing: horizontal bar on numeric MPa axis
    xhi = max(stress, allow) * 1.25
    lx = ml + (allow / xhi) * pw
    mx = ml + (max(0.0, stress) / xhi) * pw
    body = "\n".join([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>',
        f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
        f'  <rect x="{ml:.1f}" y="{mt + 66:.1f}" width="{max(2.0, mx - ml):.1f}" height="44" fill="{_NAVY if ok else _RUST}" fill-opacity="0.78"/>',
        f'  <text x="{mx + 6:.1f}" y="{mt + 92:.1f}" fill="{_INK}" font-size="10" font-weight="600">{stress:.2f} MPa ({util * 100:.0f}%)</text>',
        _legend(ml + pw - 175, mt + 8, [
            ("band", _GREEN, f"allowable <= {allow:.2f} MPa"),
            ("dash", _RUST, "bearing limit"),
        ]),
    ])
    return _axes(
        f"beam.bearing: {stress:.2f} MPa vs {allow:.2f} MPa allowable (util {util:.2f})",
        "Projected fastener bearing stress P/(n·d·t) (MPa)", "Check",
        0.0, xhi, 0.0, 1.0, body, y_labels=[(0.5, "sigma_b")],
    )


def _buckling_svg(p: dict) -> str:
    ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
    util = float(p.get("utilisation", 0.0))
    ok = util <= 1.0
    lam = max(0.0, float(p.get("lambda", 0.0)))
    lam_1 = max(1e-6, float(p.get("lambda_transition", 100.0) or 100.0))
    p_cr = max(1e-6, float(p.get("p_critical_n", 1.0) or 1.0))
    axial = max(0.0, float(p.get("axial_load_n", 0.0)) * float(p.get("safety_factor", 1.0)))
    regime = str(p.get("regime") or "euler")

    # Normalize Euler-Johnson curve by yield load P_y deduced from (lam, p_cr)
    norm_at_lam = (1.0 - 0.5 * ((lam / lam_1) ** 2)) if lam <= lam_1 else (0.5 * ((lam_1 / max(lam, 1e-6)) ** 2))
    p_y = p_cr / max(norm_at_lam, 1e-6)
    xhi = max(lam * 1.35, lam_1 * 1.9, 20.0)
    yhi = max(p_y, axial, p_cr) * 1.12

    def x_of(lv: float) -> float:
        return ml + max(0.0, min(1.0, lv / xhi)) * pw

    def y_of(load_n: float) -> float:
        return mt + ph - max(0.0, min(1.0, load_n / yhi)) * ph

    pts = []
    for i in range(1, 81):
        lv = xhi * (i / 80.0)
        frac = (1.0 - 0.5 * ((lv / lam_1) ** 2)) if lv <= lam_1 else (0.5 * ((lam_1 / lv) ** 2))
        pts.append(f"{x_of(lv):.1f},{y_of(p_y * frac):.1f}")

    lx_t = x_of(lam_1)
    mx = x_of(lam)
    body = "\n".join([
        f'  <line x1="{lx_t:.1f}" y1="{mt:.1f}" x2="{lx_t:.1f}" y2="{mt + ph:.1f}" stroke="{_MUTED}" stroke-dasharray="4 3" stroke-width="1.1"/>',
        f'  <text x="{lx_t + 4:.1f}" y="{mt + 14:.1f}" fill="{_MUTED}" font-size="8.5">Johnson | Euler (lambda_c={lam_1:.0f})</text>',
        f'  <polyline points="{" ".join(pts)}" fill="none" stroke="{_NAVY}" stroke-width="2.0"/>',
        f'  <line x1="{mx:.1f}" y1="{y_of(axial):.1f}" x2="{mx:.1f}" y2="{y_of(p_cr):.1f}" stroke="{_GREEN if ok else _RUST}" stroke-width="1.5" stroke-dasharray="3 2"/>',
        f'  <circle cx="{mx:.1f}" cy="{y_of(p_cr):.1f}" r="3.8" fill="{_NAVY}"/>',
        f'  <circle cx="{mx:.1f}" cy="{y_of(axial):.1f}" r="4.5" fill="{_GREEN if ok else _RUST}" stroke="#ffffff" stroke-width="1.2"/>',
        _legend(ml + pw - 190, mt + 22, [
            ("line", _NAVY, f"P_cr(lambda), here {p_cr:.0f} N"),
            ("dot", _GREEN if ok else _RUST, f"factored load {axial:.0f} N"),
        ]),
    ])
    return _axes(
        f"beam.buckling ({regime}): P_cr={p_cr:.0f} N vs {axial:.0f} N factored (util {util:.2f})",
        "Slenderness ratio lambda = K·L / r", "Axial load capacity (N)",
        0.0, xhi, 0.0, yhi, body,
    )


def _guard_svg(name: str, p: dict) -> str:
    probs = p.get("problems") or p.get("violations") or []
    ok = len(probs) == 0 if isinstance(probs, list) else bool(p.get("passed", True))
    slender = p.get("slenderness_l_over_h")
    if isinstance(slender, (int, float)):
        ml, mt, pw, ph = 64.0, 34.0, 436.0, 180.0
        lim = float(p.get("min_l_over_h", 8.0) or 8.0)
        xhi = max(float(slender), lim) * 1.3
        lx = ml + (lim / xhi) * pw
        mx = ml + (max(0.0, float(slender)) / xhi) * pw
        body = "\n".join([
            f'  <rect x="{lx:.1f}" y="{mt:.1f}" width="{max(1.0, ml + pw - lx):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>',
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
            f'  <rect x="{ml:.1f}" y="{mt + 66:.1f}" width="{max(2.0, mx - ml):.1f}" height="44" fill="{_NAVY if ok else _RUST}" fill-opacity="0.78"/>',
            f'  <text x="{mx + 6:.1f}" y="{mt + 92:.1f}" fill="{_INK}" font-size="10" font-weight="600">L/h = {float(slender):.1f}</text>',
            _legend(ml + pw - 190, mt + 8, [
                ("band", _GREEN, f"Euler-Bernoulli valid >= {lim:g}"),
                ("dash", _RUST, "slenderness boundary"),
            ]),
        ])
        return _axes(
            f"beam.{name}: L/h = {float(slender):.1f} (Euler-Bernoulli validity >= {lim:g})",
            "Beam span-to-depth ratio L / h", "Guard",
            0.0, xhi, 0.0, 1.0, body, y_labels=[(0.5, "L / h")],
        )

    # Booktabs-style academic table for non-scalar validity guards
    w, h = 520, 220
    n_bad = len(probs) if isinstance(probs, list) else (0 if ok else 1)
    rows = [("Check", f"beam.{name}"), ("Status", "Assumptions satisfied" if ok else f"{n_bad} violation(s)")]
    if isinstance(probs, list):
        for i, pr in enumerate(probs[:3]):
            rows.append((f"Finding {i + 1}", str(pr)[:56]))
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{w / 2:.1f}" y="24" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">beam.{_e(name)} — Model validity summary</text>',
        f'  <line x1="28" y1="42" x2="{w - 28}" y2="42" stroke="{_INK}" stroke-width="1.5"/>',
        f'  <text x="36" y="60" fill="{_INK}" font-size="10" font-weight="600">Parameter</text>',
        f'  <text x="160" y="60" fill="{_INK}" font-size="10" font-weight="600">Value</text>',
        f'  <line x1="28" y1="68" x2="{w - 28}" y2="68" stroke="{_INK}" stroke-width="0.9"/>',
    ]
    y = 90.0
    for k, v in rows:
        col = _RUST if (not ok and k != "Check") else _INK
        out.append(f'  <text x="36" y="{y:.1f}" fill="{_MUTED}" font-size="10">{_e(k)}</text>')
        out.append(f'  <text x="160" y="{y:.1f}" fill="{col}" font-size="10">{_e(v)}</text>')
        y += 24.0
    out.append(f'  <line x1="28" y1="{y - 8:.1f}" x2="{w - 28}" y2="{y - 8:.1f}" stroke="{_INK}" stroke-width="1.5"/>')
    out.append("</svg>\n")
    return "\n".join(out)


def render_beam_svg(ctx: Any, name: str, payload: dict) -> str | None:
    try:
        if name in ("deflection", "deflection_ratio"):
            svg = _deflection_svg(name, payload)
        elif name in ("bending_stress", "shear_stress", "bearing"):
            svg = _stress_svg(name, payload)
        elif name == "buckling":
            svg = _buckling_svg(payload)
        else:
            svg = _guard_svg(name, payload)
        path = ctx.out_path("beam-analytic", f"{name}.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg)
        return path
    except Exception:
        return None
