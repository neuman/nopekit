# SPDX-License-Identifier: Apache-2.0
"""Deterministic pure-stdlib SVG visualizations emitted by fdm-print gates.

Zero external dependencies, zero wall-clock timestamps, identical bytes for
identical inputs so verdict caching and determinism checks stay rock-solid.
"""
from __future__ import annotations

import html
import math
from typing import Any


_BG = "#0f172a"
_PANEL = "#1e293b"
_BORDER = "#334155"
_TEXT = "#e2e8f0"
_MUTED = "#94a3b8"
_GOOD = "#34d399"
_BAD = "#f87171"
_WARN = "#fbbf24"
_ACCENT = "#38bdf8"


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _tone(passed: bool) -> str:
    return _GOOD if passed else _BAD


def _svg_wrap(title: str, subtitle: str, passed: bool, body: str, *,
              width: int = 440, height: int = 230) -> str:
    badge_col = _tone(passed)
    badge_txt = "PASS" if passed else "FAIL"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" font-family="ui-sans-serif, system-ui, sans-serif">\n'
        f'  <rect width="{width}" height="{height}" rx="10" fill="{_BG}"/>\n'
        f'  <text x="16" y="24" fill="{_TEXT}" font-size="13" font-weight="600">{_esc(title)}</text>\n'
        f'  <text x="16" y="40" fill="{_MUTED}" font-size="10.5">{_esc(subtitle)}</text>\n'
        f'  <rect x="{width - 62}" y="11" width="46" height="20" rx="10" fill="{badge_col}" fill-opacity="0.18" '
        f'stroke="{badge_col}" stroke-width="1"/>\n'
        f'  <text x="{width - 39}" y="25" fill="{badge_col}" font-size="10" font-weight="700" '
        f'text-anchor="middle">{badge_txt}</text>\n'
        f'{body}\n'
        f'</svg>\n'
    )


def _write(ctx: Any, filename: str, content: str) -> str:
    path = ctx.out_path(filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def bed_fit_svg(ctx: Any, *, fx: float, fy: float, fz: float,
                bed_x: float, bed_y: float, bed_z: float, brim: float,
                usable_x: float, usable_y: float, util: float,
                how: str, passed: bool) -> str:
    """Top-down XY build plate + side Z height bar."""
    px, py = (fy, fx) if "rotat" in how.lower() else (fx, fy)
    # Left panel: XY build plate inside (16, 52, 230, 156)
    box_x, box_y, box_w, box_h = 16.0, 52.0, 230.0, 156.0
    max_x = max(bed_x, px, 1.0)
    max_y = max(bed_y, py, 1.0)
    scale = min((box_w - 24.0) / max_x, (box_h - 30.0) / max_y)
    bw, bh = bed_x * scale, bed_y * scale
    bx = box_x + (box_w - bw) / 2.0
    by = box_y + 10.0 + (box_h - 24.0 - bh) / 2.0
    uw, uh = max(0.0, usable_x * scale), max(0.0, usable_y * scale)
    ux, uy = bx + (bw - uw) / 2.0, by + (bh - uh) / 2.0
    pw, ph = px * scale, py * scale
    rx, ry = bx + (bw - pw) / 2.0, by + (bh - ph) / 2.0
    col = _tone(passed)

    # Right panel: Z height bar inside (264, 52, 160, 156)
    zx, zy, zw, zh = 264.0, 52.0, 160.0, 156.0
    z_max = max(bed_z, fz, 1.0)
    z_bar_h = zh - 46.0
    z_bed_y = zy + 18.0 + z_bar_h * (1.0 - bed_z / z_max)
    z_part_h = z_bar_h * (fz / z_max)
    z_part_y = zy + 18.0 + z_bar_h - z_part_h

    body = "\n".join([
        f'  <rect x="{box_x:.1f}" y="{box_y:.1f}" width="{box_w:.1f}" height="{box_h:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="#0b1220" stroke="{_MUTED}" stroke-width="1.2"/>',
        f'  <rect x="{ux:.1f}" y="{uy:.1f}" width="{uw:.1f}" height="{uh:.1f}" fill="none" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1"/>',
        f'  <rect x="{rx:.1f}" y="{ry:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="2" fill="{col}" fill-opacity="0.28" stroke="{col}" stroke-width="1.8"/>',
        f'  <text x="{box_x + box_w / 2:.1f}" y="{box_y + box_h - 6:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="middle">'
        f'XY: {px:.0f}x{py:.0f} mm on {bed_x:.0f}x{bed_y:.0f} bed (brim {brim:.1f} mm)</text>',
        f'  <rect x="{zx:.1f}" y="{zy:.1f}" width="{zw:.1f}" height="{zh:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <text x="{zx + zw / 2:.1f}" y="{zy + 14:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="middle">Z height vs {bed_z:.0f} mm max</text>',
        f'  <line x1="{zx + 22:.1f}" y1="{z_bed_y:.1f}" x2="{zx + zw - 22:.1f}" y2="{z_bed_y:.1f}" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.2"/>',
        f'  <rect x="{zx + 52:.1f}" y="{z_part_y:.1f}" width="56" height="{max(2.0, z_part_h):.1f}" rx="3" fill="{col}" fill-opacity="0.35" stroke="{col}" stroke-width="1.5"/>',
        f'  <text x="{zx + zw / 2:.1f}" y="{zy + zh - 10:.1f}" fill="{_TEXT}" font-size="10.5" font-weight="600" text-anchor="middle">'
        f'{fz:.0f} / {bed_z:.0f} mm ({util * 100:.0f}% max)</text>',
    ])
    svg = _svg_wrap(
        "fdm.bed_fit — Print bed envelope",
        f"Part {fx:.0f}x{fy:.0f}x{fz:.0f} mm ({how}), peak utilisation {util:.2f} <= 1.00",
        passed, body,
    )
    return _write(ctx, "fdm-bed-fit.svg", svg)


def min_wall_svg(ctx: Any, *, thin: float, limit: float, bead: float,
                 perims: float, nozzle: float, passed: bool) -> str:
    """Nozzle-bead wall cross-section comparing measured wall vs minimum perimeters."""
    col = _tone(passed)
    max_mm = max(thin, limit, bead * 4.0, 0.5) * 1.15
    bar_x, bar_w = 28.0, 384.0
    scale = bar_w / max_mm
    lim_x = bar_x + limit * scale
    wall_w = max(2.0, thin * scale)
    bead_px = max(4.0, bead * scale)
    n_beads = max(1, min(14, int(math.floor(thin / bead + 1e-6)) if bead > 0 else 1))
    beads_svg = []
    for i in range(n_beads):
        bx = bar_x + i * bead_px
        if bx + bead_px > bar_x + wall_w + 1.0:
            break
        beads_svg.append(
            f'  <rect x="{bx + 1:.1f}" y="88" width="{max(2.0, bead_px - 2):.1f}" height="44" rx="8" '
            f'fill="{col}" fill-opacity="0.35" stroke="{col}" stroke-width="1.4"/>'
        )
    body = "\n".join([
        f'  <rect x="16" y="54" width="408" height="154" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <rect x="{bar_x:.1f}" y="82" width="{wall_w:.1f}" height="56" rx="4" fill="{col}" fill-opacity="0.12" stroke="{col}" stroke-width="1"/>',
        *beads_svg,
        f'  <line x1="{lim_x:.1f}" y1="68" x2="{lim_x:.1f}" y2="154" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.8"/>',
        f'  <text x="{lim_x + 5:.1f}" y="77" fill="{_ACCENT}" font-size="10" font-weight="600">Min {limit:.2f} mm</text>',
        f'  <text x="{bar_x:.1f}" y="174" fill="{_TEXT}" font-size="11.5" font-weight="600">'
        f'Thinnest wall: {thin:.2f} mm ({perims:.1f} beads @ {bead:.2f} mm width)</text>',
        f'  <text x="{bar_x:.1f}" y="192" fill="{_MUTED}" font-size="10">'
        f'Nozzle {nozzle:.2f} mm · required >= {limit:.2f} mm</text>',
    ])
    svg = _svg_wrap(
        "fdm.min_wall — Wall thickness vs extruded perimeters",
        f"{thin:.2f} mm ({perims:.1f} beads) vs {limit:.2f} mm minimum",
        passed, body,
    )
    return _write(ctx, "fdm-min-wall.svg", svg)


def layer_alignment_svg(ctx: Any, *, phi: float, limit_deg: float, knock: float,
                        util: float | None, derated: float | None, passed: bool) -> str:
    """Layer-plane diagram with load vector angle and knockdown factor."""
    col = _tone(passed)
    cx, cy, r = 128.0, 168.0, 88.0
    rad_phi = math.radians(max(0.0, min(90.0, phi)))
    rad_lim = math.radians(max(0.0, min(90.0, limit_deg)))
    lx, ly = cx + r * math.cos(rad_phi), cy - r * math.sin(rad_phi)
    lim_x, lim_y = cx + r * math.cos(rad_lim), cy - r * math.sin(rad_lim)
    layers = [
        f'  <line x1="36" y1="{cy - k * 14:.1f}" x2="220" y2="{cy - k * 14:.1f}" stroke="{_BORDER}" stroke-width="1"/>'
        for k in range(6)
    ]
    right_lines = [
        f'  <text x="252" y="92" fill="{_MUTED}" font-size="10">Load angle to layers</text>',
        f'  <text x="252" y="114" fill="{_TEXT}" font-size="18" font-weight="700">{phi:.1f} deg</text>',
        f'  <text x="252" y="138" fill="{_MUTED}" font-size="10">Directional knockdown</text>',
        f'  <text x="252" y="158" fill="{col}" font-size="16" font-weight="700">{knock:.2f}x</text>',
    ]
    if util is not None and derated is not None:
        right_lines.append(
            f'  <text x="252" y="184" fill="{_TEXT}" font-size="10.5">Derated util: {derated:.2f} / 1.00</text>'
        )
    else:
        right_lines.append(
            f'  <text x="252" y="184" fill="{_MUTED}" font-size="10">Limit <= {limit_deg:.0f} deg</text>'
        )
    body = "\n".join([
        f'  <rect x="16" y="54" width="218" height="154" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <rect x="242" y="54" width="182" height="154" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *layers,
        f'  <line x1="{cx:.1f}" y1="{cy:.1f}" x2="{cx + r:.1f}" y2="{cy:.1f}" stroke="{_MUTED}" stroke-width="1.5"/>',
        f'  <line x1="{cx:.1f}" y1="{cy:.1f}" x2="{lim_x:.1f}" y2="{lim_y:.1f}" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.5"/>',
        f'  <line x1="{cx:.1f}" y1="{cy:.1f}" x2="{lx:.1f}" y2="{ly:.1f}" stroke="{col}" stroke-width="3" stroke-linecap="round"/>',
        f'  <circle cx="{lx:.1f}" cy="{ly:.1f}" r="4.5" fill="{col}"/>',
        f'  <text x="24" y="196" fill="{_MUTED}" font-size="9.5">Horizontal print layers · dashed = {limit_deg:.0f} deg limit</text>',
        *right_lines,
    ])
    svg = _svg_wrap(
        "fdm.layer_alignment — Load vs print layer plane",
        f"Load at {phi:.0f} deg from layer plane (knockdown {knock:.2f}x)",
        passed, body,
    )
    return _write(ctx, "fdm-layer-alignment.svg", svg)


def print_time_svg(ctx: Any, *, hours: float, limit_h: float, mass_g: float,
                   limit_g: float, infill: float, layer_h: float, speed: float,
                   passed: bool) -> str:
    """Horizontal budget bars for print time and filament mass."""
    t_frac = hours / limit_h if limit_h > 0 else 1.5
    m_frac = mass_g / limit_g if limit_g > 0 else 1.5
    max_frac = max(1.15, t_frac * 1.1, m_frac * 1.1)
    bx, bw = 126.0, 278.0
    lim_x = bx + (1.0 / max_frac) * bw
    tw = max(3.0, min(bw, (t_frac / max_frac) * bw))
    mw = max(3.0, min(bw, (m_frac / max_frac) * bw))
    t_col = _tone(t_frac <= 1.0)
    m_col = _tone(m_frac <= 1.0)

    body = "\n".join([
        f'  <rect x="16" y="54" width="408" height="154" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <text x="28" y="96" fill="{_TEXT}" font-size="11" font-weight="600">Print time</text>',
        f'  <rect x="{bx:.1f}" y="80" width="{bw:.1f}" height="24" rx="4" fill="#0b1220"/>',
        f'  <rect x="{bx:.1f}" y="80" width="{tw:.1f}" height="24" rx="4" fill="{t_col}" fill-opacity="0.75"/>',
        f'  <text x="{bx + 8:.1f}" y="96" fill="{_TEXT}" font-size="10.5" font-weight="600">{hours:.1f} h / {limit_h:.0f} h ({t_frac * 100:.0f}%)</text>',
        f'  <text x="28" y="144" fill="{_TEXT}" font-size="11" font-weight="600">Filament mass</text>',
        f'  <rect x="{bx:.1f}" y="128" width="{bw:.1f}" height="24" rx="4" fill="#0b1220"/>',
        f'  <rect x="{bx:.1f}" y="128" width="{mw:.1f}" height="24" rx="4" fill="{m_col}" fill-opacity="0.75"/>',
        f'  <text x="{bx + 8:.1f}" y="144" fill="{_TEXT}" font-size="10.5" font-weight="600">{mass_g:.0f} g / {limit_g:.0f} g ({m_frac * 100:.0f}%)</text>',
        f'  <line x1="{lim_x:.1f}" y1="68" x2="{lim_x:.1f}" y2="164" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.6"/>',
        f'  <text x="{lim_x:.1f}" y="66" fill="{_ACCENT}" font-size="9.5" text-anchor="middle">100% ceiling</text>',
        f'  <text x="28" y="190" fill="{_MUTED}" font-size="9.5">'
        f'Model estimate: {layer_h:.2f} mm layers · {speed:.0f} mm/s · {infill * 100:.0f}% infill</text>',
    ])
    svg = _svg_wrap(
        "fdm.print_time_est — Time & filament budget",
        f"~{hours:.1f} h of {limit_h:.0f} h · ~{mass_g:.0f} g of {limit_g:.0f} g",
        passed, body,
    )
    return _write(ctx, "fdm-print-time.svg", svg)


def overhang_svg(ctx: Any, *, mesh: Any, limit_deg: float, allow_frac: float,
                 m: dict, passed: bool) -> str:
    """Side projection of mesh silhouette with overhang face centroids + angle histogram."""
    col = _tone(passed)
    # Left panel: XZ side silhouette + overhang face centroids
    px, py, pw, ph = 16.0, 54.0, 210.0, 154.0
    dots: list[str] = []
    try:
        verts = mesh.vertices
        bmin, bmax = mesh.bounds
        span_x = max(float(bmax[0] - bmin[0]), 1e-6)
        span_z = max(float(bmax[2] - bmin[2]), 1e-6)
        sc = min((pw - 24.0) / span_x, (ph - 32.0) / span_z)
        ox = px + (pw - span_x * sc) / 2.0
        oy = py + 12.0 + (ph - 28.0 + span_z * sc) / 2.0
        # Deterministic strided sample of vertices for silhouette cloud
        n_v = len(verts)
        step = max(1, n_v // 350)
        for i in range(0, n_v, step):
            vx = ox + (float(verts[i][0]) - float(bmin[0])) * sc
            vz = oy - (float(verts[i][2]) - float(bmin[2])) * sc
            dots.append(f'  <circle cx="{vx:.1f}" cy="{vz:.1f}" r="1.2" fill="{_MUTED}" fill-opacity="0.45"/>')
        past_mask = m.get("past")
        if past_mask is not None and m.get("n_past", 0) > 0:
            centers = mesh.triangles_center[past_mask]
            step_c = max(1, len(centers) // 250)
            for i in range(0, len(centers), step_c):
                cx_ = ox + (float(centers[i][0]) - float(bmin[0])) * sc
                cz_ = oy - (float(centers[i][2]) - float(bmin[2])) * sc
                dots.append(f'  <circle cx="{cx_:.1f}" cy="{cz_:.1f}" r="2.2" fill="{_BAD}" fill-opacity="0.85"/>')
    except Exception:
        pass

    # Right panel: angle distribution bins (0..90 deg in 9 bins of 10 deg)
    rx, ry, rw, rh = 236.0, 54.0, 188.0, 154.0
    bins = [0.0] * 9
    try:
        angles = m.get("angles")
        areas = m.get("areas")
        if angles is not None and areas is not None:
            for ang, ar in zip(angles, areas):
                idx = max(0, min(8, int(float(ang) // 10.0)))
                bins[idx] += float(ar)
    except Exception:
        pass
    max_b = max(bins) if max(bins) > 0 else 1.0
    bars = []
    bw_bin = (rw - 24.0) / 9.0
    for idx, area_sum in enumerate(bins):
        bh = (area_sum / max_b) * (rh - 58.0)
        bx = rx + 12.0 + idx * bw_bin
        by = ry + rh - 36.0 - bh
        bcol = _BAD if (idx * 10.0 + 5.0) > limit_deg else _ACCENT
        bars.append(
            f'  <rect x="{bx + 1:.1f}" y="{by:.1f}" width="{bw_bin - 2:.1f}" height="{max(1.0, bh):.1f}" '
            f'rx="1.5" fill="{bcol}" fill-opacity="0.75"/>'
        )
    lim_bin_x = rx + 12.0 + (max(0.0, min(90.0, limit_deg)) / 90.0) * (rw - 24.0)

    body = "\n".join([
        f'  <rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *dots,
        f'  <text x="{px + pw / 2:.1f}" y="{py + ph - 6:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="middle">'
        f'XZ side view · {m["n_past"]} face(s) &gt; {limit_deg:.0f} deg</text>',
        f'  <rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *bars,
        f'  <line x1="{lim_bin_x:.1f}" y1="{ry + 14:.1f}" x2="{lim_bin_x:.1f}" y2="{ry + rh - 34:.1f}" '
        f'stroke="{_WARN}" stroke-dasharray="3 2" stroke-width="1.5"/>',
        f'  <text x="{rx + rw / 2:.1f}" y="{ry + rh - 20:.1f}" fill="{_TEXT}" font-size="9.5" text-anchor="middle">'
        f'Area past limit: {m["frac"] * 100:.2f}% (allow {allow_frac * 100:.2f}%)</text>',
        f'  <text x="{rx + rw / 2:.1f}" y="{ry + rh - 7:.1f}" fill="{_MUTED}" font-size="9" text-anchor="middle">'
        f'Downward face angle 0..90 deg (limit {limit_deg:.0f} deg)</text>',
    ])
    svg = _svg_wrap(
        "fdm.overhang — Overhang faces & angle distribution",
        f"Worst {m['worst']:.1f} deg vs {limit_deg:.0f} deg · {m['frac'] * 100:.2f}% area (allow {allow_frac * 100:.2f}%)",
        passed, body,
    )
    return _write(ctx, "fdm-overhang.svg", svg)


def bridge_span_svg(ctx: Any, *, mesh: Any, limit_mm: float, cantilever_mm: float,
                    m: dict, passed: bool) -> str:
    """Top-down XY mesh footprint + bridge-span comparison bars."""
    col = _tone(passed)
    px, py, pw, ph = 16.0, 54.0, 196.0, 154.0
    dots: list[str] = []
    try:
        verts = mesh.vertices
        bmin, bmax = mesh.bounds
        span_x = max(float(bmax[0] - bmin[0]), 1e-6)
        span_y = max(float(bmax[1] - bmin[1]), 1e-6)
        sc = min((pw - 24.0) / span_x, (ph - 32.0) / span_y)
        ox = px + (pw - span_x * sc) / 2.0
        oy = py + 12.0 + (ph - 28.0 + span_y * sc) / 2.0
        step = max(1, len(verts) // 320)
        for i in range(0, len(verts), step):
            vx = ox + (float(verts[i][0]) - float(bmin[0])) * sc
            vy = oy - (float(verts[i][1]) - float(bmin[1])) * sc
            dots.append(f'  <circle cx="{vx:.1f}" cy="{vy:.1f}" r="1.2" fill="{_MUTED}" fill-opacity="0.45"/>')
    except Exception:
        pass

    rx, ry, rw, rh = 222.0, 54.0, 202.0, 154.0
    worst_span = float(m.get("worst_span", 0.0))
    worst_limit = float(m.get("worst_limit", limit_mm) or limit_mm or 1.0)
    max_s = max(worst_span, worst_limit, limit_mm, 1.0) * 1.15
    bar_w = rw - 28.0
    span_w = max(3.0, (worst_span / max_s) * bar_w)
    lim_x = rx + 14.0 + (worst_limit / max_s) * bar_w

    body = "\n".join([
        f'  <rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *dots,
        f'  <text x="{px + pw / 2:.1f}" y="{py + ph - 6:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="middle">'
        f'XY plan · {m.get("n_regions", 0)} ceiling region(s)</text>',
        f'  <rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <text x="{rx + 14:.1f}" y="{ry + 24:.1f}" fill="{_MUTED}" font-size="10">Worst unsupported span</text>',
        f'  <text x="{rx + 14:.1f}" y="{ry + 46:.1f}" fill="{col}" font-size="18" font-weight="700">{worst_span:.1f} mm</text>',
        f'  <rect x="{rx + 14:.1f}" y="{ry + 62:.1f}" width="{bar_w:.1f}" height="20" rx="4" fill="#0b1220"/>',
        f'  <rect x="{rx + 14:.1f}" y="{ry + 62:.1f}" width="{span_w:.1f}" height="20" rx="4" fill="{col}" fill-opacity="0.75"/>',
        f'  <line x1="{lim_x:.1f}" y1="{ry + 54:.1f}" x2="{lim_x:.1f}" y2="{ry + 90:.1f}" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.6"/>',
        f'  <text x="{rx + 14:.1f}" y="{ry + 112:.1f}" fill="{_TEXT}" font-size="10">Limit: {worst_limit:.1f} mm ({_esc(m.get("worst_note", "bridge"))})</text>',
        f'  <text x="{rx + 14:.1f}" y="{ry + 130:.1f}" fill="{_MUTED}" font-size="9.5">'
        f'Bridge &lt;= {limit_mm:.0f} mm · cantilever &lt;= {cantilever_mm:.0f} mm</text>',
    ])
    svg = _svg_wrap(
        "fdm.bridge_span — Unsupported horizontal spans",
        f"Worst {worst_span:.1f} mm vs {worst_limit:.1f} mm ({m.get('n_regions', 0)} region(s))",
        passed, body,
    )
    return _write(ctx, "fdm-bridge-span.svg", svg)
