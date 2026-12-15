# SPDX-License-Identifier: Apache-2.0
"""Publication-style scientific SVG plots for firmware-ci gates (pure stdlib)."""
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


def _table_svg(title: str, subtitle: str, rows: Sequence[tuple[str, str, bool]]) -> str:
    w = 520
    h = max(170, 102 + 25 * len(rows))
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
        f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
        f'  <text x="{w / 2:.1f}" y="24" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">{_e(title)}</text>',
        f'  <text x="{w / 2:.1f}" y="40" fill="{_MUTED}" font-size="9.5" text-anchor="middle">{_e(subtitle[:78])}</text>',
        f'  <line x1="32" y1="52" x2="{w - 32}" y2="52" stroke="{_INK}" stroke-width="1.5"/>',
        f'  <text x="40" y="70" fill="{_INK}" font-size="10" font-weight="600">Field</text>',
        f'  <text x="170" y="70" fill="{_INK}" font-size="10" font-weight="600">Observed</text>',
        f'  <line x1="32" y1="78" x2="{w - 32}" y2="78" stroke="{_INK}" stroke-width="0.9"/>',
    ]
    y = 99.0
    for idx, (k, v, ok) in enumerate(rows):
        if idx > 0:
            out.append(f'  <line x1="32" y1="{y - 16:.1f}" x2="{w - 32}" y2="{y - 16:.1f}" stroke="{_GRID}" stroke-width="0.6"/>')
        col = _INK if ok else _RUST
        out.append(f'  <text x="40" y="{y:.1f}" fill="{_MUTED}" font-size="9.5">{_e(k)}</text>')
        out.append(f'  <text x="170" y="{y:.1f}" fill="{col}" font-size="9.5" font-family="DejaVu Sans Mono, monospace">{_e(str(v)[:50])}</text>')
        y += 25.0
    out.append(f'  <line x1="32" y1="{y - 11:.1f}" x2="{w - 32}" y2="{y - 11:.1f}" stroke="{_INK}" stroke-width="1.5"/>')
    out.append("</svg>\n")
    return "\n".join(out)


def ci_job_svg(ctx: Any, *, job: str, step: str, command: str, shell: str,
               summary: str, ok: bool) -> str | None:
    try:
        rows = [
            ("Workflow job", job, True),
            ("Build step", step, True),
            ("Build command", command, True),
            ("Shell mode", shell or "default (bash -e {0})", True),
            ("Masking audit", summary, ok),
        ]
        path = ctx.out_path("firmware-ci", "fw-ci-job.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_table_svg("fw.ci_job — CI build workflow audit", summary, rows))
        return path
    except Exception:
        return None


def image_fits_svg(ctx: Any, *, measured_pct: float, limit_pct: float,
                   detail: str, ok: bool) -> str | None:
    try:
        w, h = 520, 220
        ml, mr, mt, mb = 64.0, 24.0, 36.0, 46.0
        pw, ph = w - ml - mr, h - mt - mb
        xhi = max(110.0, measured_pct * 1.15, limit_pct * 1.1)

        def x_of(v: float) -> float:
            return ml + max(0.0, min(1.0, v / xhi)) * pw

        lx = x_of(limit_pct)
        x100 = x_of(100.0)
        mx = x_of(measured_pct)
        lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
            f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
            f'  <text x="{w / 2:.1f}" y="22" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">'
            f'fw.image_fits: {measured_pct:.1f}% of app region (limit &lt;= {limit_pct:g}%)</text>',
        ]
        for tick in (0, 20, 40, 60, 80, 100):
            if tick <= xhi:
                gx = x_of(float(tick))
                lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
                lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
                lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{tick}%</text>')
        lines.extend([
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>',
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_OCHRE}" stroke-dasharray="5 3" stroke-width="1.4"/>',
            f'  <line x1="{x100:.1f}" y1="{mt:.1f}" x2="{x100:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-width="1.3"/>',
            f'  <rect x="{ml:.1f}" y="{mt + 48:.1f}" width="{max(2.0, mx - ml):.1f}" height="38" fill="{_NAVY if ok else _RUST}" fill-opacity="0.82"/>',
            f'  <text x="{mx + 6:.1f}" y="{mt + 71:.1f}" fill="{_INK}" font-size="10" font-weight="600">{measured_pct:.1f}%</text>',
            f'  <text x="{ml + 6:.1f}" y="{mt + ph - 8:.1f}" fill="{_MUTED}" font-size="8.5">{_e(detail[:74])}</text>',
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
            f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">App partition flash utilization (%)</text>',
            "</svg>\n",
        ])
        path = ctx.out_path("firmware-ci", "fw-image-fits.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path
    except Exception:
        return None


def tx_power_svg(ctx: Any, *, rows: Sequence[dict], limit_dbm: float, ok: bool) -> str | None:
    try:
        w = 520
        n = max(1, len(rows))
        ml, mr, mt, mb = 132.0, 48.0, 36.0, 46.0
        ph = max(130.0, n * 30.0)
        h = int(mt + ph + mb)
        pw = w - ml - mr
        vals = [float(r.get("judged_dbm") if r.get("judged_dbm") is not None else r.get("floor_dbm", 0.0)) for r in rows]
        xlo = min([-20.0] + [v - 2.0 for v in vals] + [limit_dbm - 4.0])
        xhi = max([12.0] + [v + 3.0 for v in vals] + [limit_dbm + 4.0])

        def x_of(v: float) -> float:
            return ml + max(0.0, min(1.0, (v - xlo) / (xhi - xlo))) * pw

        lx = x_of(limit_dbm)
        x0 = x_of(0.0)
        lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'font-family="DejaVu Sans, Liberation Sans, Arial, sans-serif">',
            f'  <rect width="{w}" height="{h}" fill="{_PAPER}"/>',
            f'  <text x="{w / 2:.1f}" y="22" fill="{_INK}" font-size="11.5" font-weight="600" text-anchor="middle">'
            f'fw.tx_power: BLE TX setting vs grant ceiling (&lt;= {limit_dbm:g} dBm)</text>',
        ]
        for k in range(6):
            t = k / 5.0
            gx = ml + t * pw
            xv = xlo + t * (xhi - xlo)
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt:.1f}" x2="{gx:.1f}" y2="{mt + ph:.1f}" stroke="{_GRID}" stroke-dasharray="2 2" stroke-width="0.8"/>')
            lines.append(f'  <line x1="{gx:.1f}" y1="{mt + ph:.1f}" x2="{gx:.1f}" y2="{mt + ph + 4:.1f}" stroke="{_INK}" stroke-width="0.9"/>')
            lines.append(f'  <text x="{gx:.1f}" y="{mt + ph + 16:.1f}" fill="{_INK}" font-size="9.5" text-anchor="middle">{xv:+.0f}</text>')

        lines.append(f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{max(1.0, lx - ml):.1f}" height="{ph:.1f}" fill="{_GREEN}" fill-opacity="0.12"/>')
        lines.append(f'  <line x1="{x0:.1f}" y1="{mt:.1f}" x2="{x0:.1f}" y2="{mt + ph:.1f}" stroke="{_MUTED}" stroke-width="0.9"/>')
        step = ph / n
        bh = min(16.0, step * 0.55)
        for idx, row in enumerate(rows):
            cy = mt + (idx + 0.5) * step
            val = float(row.get("judged_dbm") if row.get("judged_dbm") is not None else row.get("floor_dbm", 0.0))
            lbl = str(row.get("profile") or row.get("file") or f"cfg-{idx + 1}")[:18]
            col = _RUST if val > limit_dbm else _NAVY
            bx0, bx1 = min(x0, x_of(val)), max(x0, x_of(val))
            lines.append(f'  <text x="{ml - 8:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9.5" text-anchor="end">{_e(lbl)}</text>')
            lines.append(f'  <rect x="{bx0:.1f}" y="{cy - bh / 2:.1f}" width="{max(2.0, bx1 - bx0):.1f}" height="{bh:.1f}" fill="{col}" fill-opacity="0.82"/>')
            lines.append(f'  <text x="{bx1 + 5:.1f}" y="{cy + 3.5:.1f}" fill="{_INK}" font-size="9">{val:+.1f} dBm</text>')

        lines.extend([
            f'  <line x1="{lx:.1f}" y1="{mt:.1f}" x2="{lx:.1f}" y2="{mt + ph:.1f}" stroke="{_RUST}" stroke-dasharray="5 3" stroke-width="1.5"/>',
            f'  <rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{ph:.1f}" fill="none" stroke="{_INK}" stroke-width="1.0"/>',
            f'  <text x="{ml + pw / 2:.1f}" y="{h - 8:.1f}" fill="{_INK}" font-size="10.5" text-anchor="middle">BLE transmit power setting (dBm)</text>',
            "</svg>\n",
        ])
        path = ctx.out_path("firmware-ci", "tx_power", "fw-tx-power.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return path
    except Exception:
        return None
