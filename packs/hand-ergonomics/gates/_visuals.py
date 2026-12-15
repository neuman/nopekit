# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for hand-ergonomics gates (pure stdlib)."""
from __future__ import annotations

import html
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


def _legend(x: float, y: float, items: Sequence[tuple[str, str, str]]) -> str:
    h = 10 + 15 * len(items)
    w = max(145.0, max(len(lbl) * 5.5 + 34.0 for _, _, lbl in items))
    out = [f'  <rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#ffffff" fill-opacity="0.92" stroke="#9ca3af" stroke-width="0.8"/>']
    for i, (kind, col, lbl) in enumerate(items):
        ry = y + 12.0 + i * 15.0
        if kind == "band":
            out.append(f'  <rect x="{x + 8:.1f}" y="{ry - 6:.1f}" width="16" height="8" fill="{col}" fill-opacity="0.78" stroke="{col}" stroke-width="0.6"/>')
        elif kind == "dash":
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8" stroke-dasharray="4 2"/>')
        else:
            out.append(f'  <line x1="{x + 8:.1f}" y1="{ry - 2:.1f}" x2="{x + 24:.1f}" y2="{ry - 2:.1f}" stroke="{col}" stroke-width="1.8"/>')
        out.append(f'  <text x="{x + 30:.1f}" y="{ry + 1:.1f}" fill="{_INK}" font-size="9">{_e(lbl)}</text>')
    return "\n".join(out)


def digit_reach_svg(ctx: Any, payload: dict) -> str | None:
    try:
        controls = payload.get("controls") or {}
        judged = [(cid, row) for cid, row in controls.items() if row.get("judged")]
        judged.sort(key=lambda item: min(float(item[1].get("women_pct", 0.0)), float(item[1].get("men_pct", 0.0))))
        shown = judged[:8]
        acc = payload.get("acceptance") or {}
        limit = float(acc.get("limit_pct", 95.0))
        measured = float(payload.get("measured_pct", 0.0))
        d_mm = float(payload.get("handle_diameter_mm", 0.0))

        w = 540
        n = max(1, len(shown))
        ml, mr, mt, mb = 112.0, 48.0, 38.0, 46.0
        ph = max(150.0, n * 26.0)
        h = int(mt + ph + mb)
        pw = w - ml - mr

        def x_of(pct: float) -> float:
            return ml + max(0.0, min(100.0, pct)) / 100.0 * pw

        lx = x_of(limit)
        lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
            f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
            f'  <text x="{w / 2:.1f}" y="22" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">'
            f'ANSUR 1988 digit reach by control (worst-sex {measured:.1f}% vs {limit:g}%, D={d_mm:g} mm)</text>',
        ]
        for tick in (0, 20, 40, 60, 80, 100):
            gx = x_of(float(tick))
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{tick}%</text>')

        lines.append(f'  <rect x="{lx:.1f}" y="{mt:.1f}" width="{max(1.0, ml + pw - lx):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>')
        step = ph / n
        bh = min(8.5, step * 0.34)
        for idx, (cid, row) in enumerate(shown):
            cy = mt + (idx + 0.5) * step
            wf = float(row.get("women_pct", 0.0))
            mf = float(row.get("men_pct", 0.0))
            w_col = _RUST if wf < limit else _NAVY
            m_col = _RUST if mf < limit else _OCHRE
            lines.append(f'  <text x="{ml - 8:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(cid[:15])}</text>')
            lines.append(f'  <rect x="{ml:.1f}" y="{cy - bh - 0.5:.1f}" width="{max(1.5, x_of(wf) - ml):.1f}" height="{bh:.1f}" fill="{w_col}" fill-opacity="0.85"/>')
            lines.append(f'  <rect x="{ml:.1f}" y="{cy + 0.5:.1f}" width="{max(1.5, x_of(mf) - ml):.1f}" height="{bh:.1f}" fill="{m_col}" fill-opacity="0.72"/>')
            lines.append(f'  <text x="{max(x_of(wf), x_of(mf)) + 5:.1f}" y="{cy + 3:.1f}" fill="{_MUTED}" font-size="8.5">{min(wf, mf):.1f}%</text>')

        lines.append(f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>')
        lines.append(_legend(ml + 8, mt + 6, [
            ("band", _NAVY, "Women (n=2,208)"),
            ("band", _OCHRE, "Men (n=1,774)"),
            ("dash", _RUST, f"limit >= {limit:g}%"),
        ]))
        lines.extend([
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
            f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">ANSUR 1988 subjects accommodated (%)</text>',
            "</svg>\n",
        ])
        path = ctx.out_path("hand-ergonomics", "ergo-digit-reach.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path
    except Exception:
        return None


def layout_agrees_svg(ctx: Any, payload: dict) -> str | None:
    try:
        controls = payload.get("controls") or {}
        drawn = [(cid, float(row.get("off_mm", 0.0))) for cid, row in controls.items() if row.get("drawn")]
        drawn.sort(key=lambda item: -item[1])
        shown = drawn[:8]
        tol = float(payload.get("position_tol_mm", 0.5))
        dis = payload.get("disagreements") or []
        xhi = max([v for _, v in shown] + [tol, 0.5]) * 1.25

        w = 540
        n = max(1, len(shown))
        ml, mr, mt, mb = 112.0, 52.0, 38.0, 46.0
        ph = max(140.0, n * 24.0)
        h = int(mt + ph + mb)
        pw = w - ml - mr

        def x_of(mm: float) -> float:
            return ml + max(0.0, min(1.0, mm / xhi)) * pw

        lx = x_of(tol)
        lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
            f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
            f'  <text x="{w / 2:.1f}" y="22" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">'
            f'ergo.layout_agrees: Drawn cap offset vs declared layout ({len(dis)} structural disagreement(s))</text>',
        ]
        for k in range(6):
            t = k / 5.0
            gx = ml + t * pw
            xv = t * xhi
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{xv:.2g}</text>')

        lines.append(f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>')
        step = ph / n
        bh = min(14.0, step * 0.6)
        for idx, (cid, off) in enumerate(shown):
            cy = mt + (idx + 0.5) * step
            col = _RUST if off > tol else _NAVY
            bw = max(2.0, x_of(off) - ml)
            lines.append(f'  <text x="{ml - 8:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(cid[:15])}</text>')
            lines.append(f'  <rect x="{ml:.1f}" y="{cy - bh / 2:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{col}" fill-opacity="0.82"/>')
            lines.append(f'  <text x="{ml + bw + 5:.1f}" y="{cy + 3.5:.1f}" fill="{_MUTED}" font-size="9">{off:.2f} mm</text>')

        lines.append(f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.4"/>')
        lines.append(_legend(ml + pw - 160, mt + 6, [
            ("band", _GREEN, f"within <= {tol:g} mm"),
            ("dash", _RUST, "cap tolerance"),
        ]))
        lines.extend([
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
            f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">Cap top offset from declared position (mm)</text>',
            "</svg>\n",
        ])
        path = ctx.out_path("hand-ergonomics", "ergo-layout-agrees.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path
    except Exception:
        return None
