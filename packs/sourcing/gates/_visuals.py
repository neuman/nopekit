# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for sourcing (BOM) gates (pure stdlib)."""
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


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    av = abs(v)
    if av >= 1e4 or av < 0.01:
        return f"{v:.1e}"
    if av >= 10:
        return f"{v:.0f}"
    return f"{v:.2g}"


def _hbar_axes(title: str, xlabel: str, rows: Sequence[tuple[str, float, str, str]],
               xhi: float, *, limit: float | None = None, limit_label: str = "",
               w: int = 520, h: int = 260) -> str:
    ml, mr, mt, mb = 128.0, 56.0, 34.0, 44.0
    pw, ph = w - ml - mr, h - mt - mb
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{w / 2:.1f}" y="21" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
    ]
    for k in range(6):
        t = k / 5.0
        gx = ml + t * pw
        xv = t * xhi
        lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
        lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
        lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{_e(_fmt(xv))}</text>')

    if limit is not None and limit > 0:
        lx = ml + min(1.0, limit / max(xhi, 1e-9)) * pw
        lines.append(f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.09"/>')

    n = max(1, len(rows))
    step = ph / n
    bh = min(20.0, step * 0.62)
    for idx, (label, val, col, val_txt) in enumerate(rows):
        cy = mt + (idx + 0.5) * step
        bw = max(2.0, min(pw, (max(0.0, val) / max(xhi, 1e-9)) * pw))
        lines.append(f'  <text x="{ml - 8:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(label)}</text>')
        lines.append(f'  <rect x="{ml:.1f}" y="{cy - bh / 2:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{col}" fill-opacity="0.80"/>')
        lines.append(f'  <text x="{ml + bw + 5:.1f}" y="{cy + 3.5:.1f}" fill="{_MUTED}" font-size="9">{_e(val_txt)}</text>')

    if limit is not None and limit > 0:
        lx = ml + min(1.0, limit / max(xhi, 1e-9)) * pw
        lines.append(f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>')
        if limit_label:
            lines.append(f'  <text x="{lx + 4:.1f}" y="{mt + 12:.1f}" fill="{_RUST}" font-size="8.5" font-weight="600">{_e(limit_label)}</text>')

    lines.extend([
        f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
        f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">{_e(xlabel)}</text>',
        "</svg>\n",
    ])
    return "\n".join(lines)


def _cost_svg(p: dict) -> str:
    lines = list(p.get("lines") or ())
    cur = str(p.get("currency") or "USD")
    per_unit = float(p.get("per_unit") or 0.0)
    run_total = float(p.get("run_total") or 0.0)
    ranked = sorted(lines, key=lambda r: -float(r.get("line_total", r.get("extended", 0.0)) or 0.0))[:6]
    max_v = max([float(r.get("line_total", r.get("extended", 0.0)) or 0.0) for r in ranked] or [1.0]) * 1.15
    rows = []
    for idx, row in enumerate(ranked):
        val = float(row.get("line_total", row.get("extended", 0.0)) or 0.0)
        ref = str(row.get("ref") or row.get("part") or f"line-{idx + 1}")[:18]
        rows.append((ref, val, _NAVY, f"{val:.2f}"))
    return _hbar_axes(
        f"bom.cost: {per_unit:.2f} {cur}/unit · {run_total:.2f} {cur} total ({len(lines)} lines)",
        f"Extended line cost ({cur})", rows, max_v,
    )


def _availability_svg(p: dict) -> str:
    lines = list(p.get("lines") or ())
    budget = p.get("lead_time_budget_weeks")
    longest = p.get("longest_weeks")
    ranked = sorted([r for r in lines if isinstance(r.get("lead_time_weeks"), (int, float))],
                    key=lambda r: -float(r["lead_time_weeks"]))[:6]
    hi = max([float(r["lead_time_weeks"]) for r in ranked] + ([float(budget)] if isinstance(budget, (int, float)) else []) + [1.0]) * 1.2
    rows = []
    for idx, row in enumerate(ranked):
        wks = float(row["lead_time_weeks"])
        ref = str(row.get("ref") or f"line-{idx + 1}")[:18]
        over = isinstance(budget, (int, float)) and wks > float(budget)
        rows.append((ref, wks, _RUST if over else _NAVY, f"{wks:.1f}w"))
    lim = float(budget) if isinstance(budget, (int, float)) else None
    sub = f"longest {longest if longest is not None else '?'}w vs {budget if budget is not None else 'no'}w budget"
    return _hbar_axes(
        f"bom.availability: Lead-time profile ({sub})",
        "Supplier lead time (weeks)", rows, hi,
        limit=lim, limit_label=(f"budget {lim:g}w" if lim is not None else ""),
    )


def _table_svg(title: str, subtitle: str, rows: Sequence[tuple[str, str, bool]]) -> str:
    w = 520
    h = max(180, 108 + 26 * len(rows))
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{w / 2:.1f}" y="24" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
        f'  <text x="{w / 2:.1f}" y="40" fill="{_MUTED}" font-size="9.5" text-anchor="middle">{_e(subtitle)}</text>',
        f'  <line x1="36" y1="54" x2="{w - 36}" y2="54" stroke="{_INK}" stroke-width="1.5"/>',
        f'  <text x="44" y="72" fill="{_INK}" font-size="10" font-weight="600">Metric</text>',
        f'  <text x="330" y="72" fill="{_INK}" font-size="10" font-weight="600" text-anchor="end">Value</text>',
        f'  <text x="{w - 44}" y="72" fill="{_INK}" font-size="10" font-weight="600" text-anchor="end">Assessment</text>',
        f'  <line x1="36" y1="80" x2="{w - 36}" y2="80" stroke="{_INK}" stroke-width="0.9"/>',
    ]
    y = 102.0
    for idx, (label, val, good) in enumerate(rows):
        if idx > 0:
            out.append(f'  <line x1="36" y1="{y - 16:.1f}" x2="{w - 36}" y2="{y - 16:.1f}" stroke="{_GRID}" stroke-width="0.6"/>')
        col = _GREEN if good else _RUST
        out.append(f'  <text x="44" y="{y:.1f}" fill="{_INK}" font-size="10">{_e(label)}</text>')
        out.append(f'  <text x="330" y="{y:.1f}" fill="{_INK}" font-size="10" font-family="DejaVu Sans Mono, monospace" text-anchor="end">{_e(val)}</text>')
        out.append(f'  <text x="{w - 44}" y="{y:.1f}" fill="{col}" font-size="9.5" font-weight="600" text-anchor="end">{"within spec" if good else "out of spec"}</text>')
        y += 26.0
    out.append(f'  <line x1="36" y1="{y - 12:.1f}" x2="{w - 36}" y2="{y - 12:.1f}" stroke="{_INK}" stroke-width="1.5"/>')
    out.append("</svg>\n")
    return "\n".join(out)


def render_sourcing_svg(ctx: Any, json_name: str, payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    stem = json_name.rsplit(".", 1)[0]
    try:
        if stem == "bom_cost":
            svg = _cost_svg(payload)
        elif stem == "bom_availability":
            svg = _availability_svg(payload)
        elif stem == "bom_complete":
            inc = len(payload.get("incomplete") or ())
            tot = int(payload.get("lines") or 0)
            svg = _table_svg(
                "bom.complete — Orderable BOM line audit", f"{tot} total lines checked",
                [("Total BOM lines", str(tot), tot > 0),
                 ("Complete & orderable lines", str(tot - inc), inc == 0),
                 ("Incomplete lines", str(inc), inc == 0)],
            )
        elif stem == "bom_moq":
            idle = float(payload.get("total_idle_capital") or 0.0)
            lim = float(payload.get("idle_capital_limit") or 0.0)
            ok = idle <= lim
            svg = _table_svg(
                "bom.moq — MOQ idle capital audit", f"Idle capital {idle:.2f} vs budget {lim:.2f}",
                [("Total MOQ idle capital", f"{idle:.2f}", ok),
                 ("Allowed idle capital limit", f"{lim:.2f}", True)],
            )
        else:
            bad = len(payload.get("violations") or payload.get("single_source") or payload.get("mismatched") or ())
            svg = _table_svg(
                f"{stem.replace('_', '.')} — Procurement rule audit", f"{bad} finding(s)",
                [("Rule findings", str(bad), bad == 0)],
            )
        path = ctx.out_path(f"{stem}.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg)
        return path
    except Exception:
        return None
