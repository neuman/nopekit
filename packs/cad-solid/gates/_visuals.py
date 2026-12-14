# SPDX-License-Identifier: Apache-2.0
"""Deterministic pure-stdlib SVG visualizations emitted by cad-solid gates.

Zero external dependencies, zero wall-clock timestamps, identical bytes for
identical inputs.
"""
from __future__ import annotations

import html
from typing import Any, Sequence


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


def _write_svg(ctx: Any, filename: str, content: str) -> str:
    path = ctx.out_path("cad-solid", filename)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def bounding_svg(ctx: Any, *, bbox: Sequence[float], limit: Sequence[float],
                 worst: float, passed: bool) -> str:
    """3-axis orthographic envelope bars (X, Y, Z) + proportional XY box preview."""
    col = _tone(passed)
    # Left panel: X, Y, Z utilisation bars
    bx, bw = 54.0, 178.0
    ratios = [bbox[i] / limit[i] if limit[i] > 0 else 1.5 for i in range(3)]
    max_r = max(1.15, max(ratios) * 1.1)
    lim_x = bx + (1.0 / max_r) * bw
    axis_bars = []
    for i, ax in enumerate(("X", "Y", "Z")):
        y = 76.0 + i * 40.0
        rw = max(3.0, min(bw, (ratios[i] / max_r) * bw))
        acol = _tone(ratios[i] <= 1.0)
        axis_bars.extend([
            f'  <text x="28" y="{y + 15:.1f}" fill="{_TEXT}" font-size="11.5" font-weight="600">{ax}</text>',
            f'  <rect x="{bx:.1f}" y="{y:.1f}" width="{bw:.1f}" height="22" rx="4" fill="#0b1220"/>',
            f'  <rect x="{bx:.1f}" y="{y:.1f}" width="{rw:.1f}" height="22" rx="4" fill="{acol}" fill-opacity="0.75"/>',
            f'  <text x="{bx + 7:.1f}" y="{y + 15:.1f}" fill="{_TEXT}" font-size="10" font-weight="600">'
            f'{bbox[i]:.1f} / {limit[i]:.1f} mm ({ratios[i] * 100:.0f}%)</text>',
        ])

    # Right panel: XY box inside allowable envelope
    px, py, pw, ph = 256.0, 54.0, 168.0, 154.0
    max_xy = max(limit[0], limit[1], bbox[0], bbox[1], 1.0)
    sc = min((pw - 26.0) / max_xy, (ph - 40.0) / max_xy)
    lw, lh = limit[0] * sc, limit[1] * sc
    lx = px + (pw - lw) / 2.0
    ly = py + 14.0 + (ph - 34.0 - lh) / 2.0
    ew, eh = bbox[0] * sc, bbox[1] * sc
    ex = px + (pw - ew) / 2.0
    ey = py + 14.0 + (ph - 34.0 - eh) / 2.0

    body = "\n".join([
        f'  <rect x="16" y="54" width="230" height="154" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *axis_bars,
        f'  <line x1="{lim_x:.1f}" y1="68" x2="{lim_x:.1f}" y2="188" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.5"/>',
        f'  <text x="{lim_x:.1f}" y="200" fill="{_ACCENT}" font-size="9" text-anchor="middle">100% envelope</text>',
        f'  <rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        f'  <rect x="{lx:.1f}" y="{ly:.1f}" width="{lw:.1f}" height="{lh:.1f}" fill="none" stroke="{_ACCENT}" stroke-dasharray="4 3" stroke-width="1.2"/>',
        f'  <rect x="{ex:.1f}" y="{ey:.1f}" width="{ew:.1f}" height="{eh:.1f}" rx="2" fill="{col}" fill-opacity="0.32" stroke="{col}" stroke-width="1.6"/>',
        f'  <text x="{px + pw / 2:.1f}" y="{py + ph - 8:.1f}" fill="{_MUTED}" font-size="9.5" text-anchor="middle">'
        f'XY plan · peak {worst * 100:.0f}%</text>',
    ])
    svg = _svg_wrap(
        "cad.bounding — Assembly envelope check",
        f"{bbox[0]:.1f}x{bbox[1]:.1f}x{bbox[2]:.1f} mm vs {limit[0]:.1f}x{limit[1]:.1f}x{limit[2]:.1f} mm limit",
        passed, body,
    )
    return _write_svg(ctx, "cad-bounding.svg", svg)


def wall_thickness_svg(ctx: Any, *, distances: Sequence[float], limit: float,
                       worst_value: float, worst_part: str,
                       worst_point: Sequence[float], sampled: int, cast: int,
                       passed: bool) -> str:
    """Histogram of inward ray-cast wall thicknesses vs process minimum."""
    col = _tone(passed)
    px, py, pw, ph = 16.0, 54.0, 408.0, 154.0
    vals = [float(v) for v in distances if v > 0.0]
    hi = max(limit * 2.5, min(max(vals) if vals else limit * 2.0, max(limit * 6.0, worst_value * 3.0)), 1.0)
    n_bins = 16
    bins = [0] * n_bins
    for v in vals:
        idx = min(n_bins - 1, max(0, int((v / hi) * n_bins)))
        bins[idx] += 1
    max_b = max(bins) if max(bins) > 0 else 1
    chart_x, chart_w, chart_b, chart_h = px + 18.0, pw - 36.0, py + ph - 44.0, ph - 66.0
    bw = chart_w / n_bins
    bars = []
    for i, cnt in enumerate(bins):
        bh = (cnt / max_b) * chart_h
        bx = chart_x + i * bw
        by = chart_b - bh
        bin_mid = (i + 0.5) * (hi / n_bins)
        bcol = _BAD if bin_mid < limit else _ACCENT
        bars.append(
            f'  <rect x="{bx + 1:.1f}" y="{by:.1f}" width="{max(1.0, bw - 2):.1f}" '
            f'height="{max(1.0, bh):.1f}" rx="1.5" fill="{bcol}" fill-opacity="0.78"/>'
        )
    lim_x = chart_x + max(0.0, min(1.0, limit / hi)) * chart_w
    min_x = chart_x + max(0.0, min(1.0, worst_value / hi)) * chart_w
    pt_str = ", ".join(f"{c:.1f}" for c in worst_point)
    body = "\n".join([
        f'  <rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="6" fill="{_PANEL}" stroke="{_BORDER}"/>',
        *bars,
        f'  <line x1="{lim_x:.1f}" y1="{py + 12:.1f}" x2="{lim_x:.1f}" y2="{chart_b + 2:.1f}" stroke="{_WARN}" stroke-dasharray="4 3" stroke-width="1.6"/>',
        f'  <line x1="{min_x:.1f}" y1="{py + 12:.1f}" x2="{min_x:.1f}" y2="{chart_b + 2:.1f}" stroke="{col}" stroke-width="2"/>',
        f'  <text x="{chart_x:.1f}" y="{chart_b + 16:.1f}" fill="{_TEXT}" font-size="10.5" font-weight="600">'
        f'Min wall {worst_value:.2f} mm (limit >= {limit:.2f} mm) on {_esc(worst_part)} @ ({pt_str})</text>',
        f'  <text x="{chart_x:.1f}" y="{chart_b + 31:.1f}" fill="{_MUTED}" font-size="9.5">'
        f'Ray-cast thickness distribution ({sampled}/{cast} rays hit · x-axis 0..{hi:.1f} mm)</text>',
    ])
    svg = _svg_wrap(
        "cad.wall_thickness — Inward ray-cast thickness distribution",
        f"Thinnest {worst_value:.3f} mm vs {limit:.3f} mm min ({sampled}/{cast} rays)",
        passed, body,
    )
    return _write_svg(ctx, "cad-wall-thickness.svg", svg)


def mesh_scorecard_svg(ctx: Any, *, filename: str, gate_id: str, heading: str,
                       subtitle: str, metrics: Sequence[tuple[str, str, bool]],
                       passed: bool) -> str:
    """Crisp per-gate mesh topology / solid-integrity scorecard."""
    cards = []
    n = max(1, len(metrics))
    gap = 10.0
    card_w = (408.0 - gap * (n - 1)) / n
    for i, (label, val, ok) in enumerate(metrics):
        cx = 16.0 + i * (card_w + gap)
        c_col = _GOOD if ok else _BAD
        cards.extend([
            f'  <rect x="{cx:.1f}" y="66" width="{card_w:.1f}" height="126" rx="8" fill="{_PANEL}" stroke="{_BORDER}"/>',
            f'  <rect x="{cx:.1f}" y="66" width="{card_w:.1f}" height="4" rx="2" fill="{c_col}"/>',
            f'  <text x="{cx + card_w / 2:.1f}" y="102" fill="{_MUTED}" font-size="10" text-anchor="middle">{_esc(label)}</text>',
            f'  <text x="{cx + card_w / 2:.1f}" y="142" fill="{c_col}" font-size="18" font-weight="700" text-anchor="middle">{_esc(val)}</text>',
            f'  <text x="{cx + card_w / 2:.1f}" y="172" fill="{_MUTED}" font-size="9.5" text-anchor="middle">{"OK" if ok else "DEFECT"}</text>',
        ])
    svg = _svg_wrap(f"{gate_id} — {heading}", subtitle, passed, "\n".join(cards))
    return _write_svg(ctx, filename, svg)
