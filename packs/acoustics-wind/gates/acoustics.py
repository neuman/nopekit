# SPDX-License-Identifier: Apache-2.0
"""Closed-form Helmholtz vessel-whistle and wind-cavity falsifiers."""
from __future__ import annotations

import math
import os
from typing import Any

from nopekit.gates import GateContext, gate
from nopekit.modelio import load_path as _load_path
from nopekit.models import NegativeControl, Tier, Verdict

_VIS = _load_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_visuals.py"))

RHO_AIR_KG_M3 = 1.20
DEFAULT_TEMP_C = 22.0
DEFAULT_STROUHAL = 0.20
DEFAULT_PITCH_TOL_PCT = 5.0
DEFAULT_INTERVAL_TOL_ST = 0.5


def _speed_of_sound(temp_c: float) -> float:
    """Speed of sound in dry air (m/s), Rayleigh / ISO 9613 linearisation."""
    return 331.3 * math.sqrt(1.0 + temp_c / 273.15)


def _aperture_conductivity_m(area_mm2: float, neck_mm: float) -> float:
    """Acoustic conductivity G = A / L_eff (metres) with Chanaud/Rayleigh end correction."""
    area_m2 = area_mm2 * 1e-6
    neck_m = neck_mm * 1e-3
    d_eq_m = math.sqrt(4.0 * area_m2 / math.pi)
    l_eff_m = neck_m + 0.85 * d_eq_m
    return area_m2 / l_eff_m


def _helmholtz_hz(vol_mm3: float, conductivity_m: float, temp_c: float) -> float:
    c = _speed_of_sound(temp_c)
    vol_m3 = vol_mm3 * 1e-9
    return (c / (2.0 * math.pi)) * math.sqrt(conductivity_m / vol_m3)


def _num(ctx: GateContext, key: str, default: float | None = None) -> float | None:
    raw = ctx.param(key)
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def _skip(gid: str, missing: list[str]) -> Verdict:
    return Verdict(
        gate=gid, passed=False, skipped=True,
        skip_reason=f"missing or invalid numeric model key(s): {', '.join(missing)}",
    )


@gate(
    id="acoustics.cavity_validity",
    title="Lumped Helmholtz compactness limit (chamber < lambda / 4)",
    claims=["acoustics", "pitch", "frequency", "whistle", "ocarina", "model-validity"],
    tier=Tier.INSTANT,
    basis="sourced",
    settles="acoustic regime validity",
    negative_control=NegativeControl(
        fixture="selftest/bad_acoustics.py:non_compact_chamber",
        note="chamber length 320 mm exceeds lambda/4 (~243 mm at 355 Hz), breaking lumped Helmholtz",
    ),
)
def cavity_validity(ctx: GateContext) -> Verdict:
    vol = _num(ctx, "cavity_volume_mm3")
    win_a = _num(ctx, "window_area_mm2")
    win_t = _num(ctx, "window_neck_mm")
    l_max = _num(ctx, "cavity_max_dim_mm")
    miss = [k for k, v in (
        ("cavity_volume_mm3", vol), ("window_area_mm2", win_a),
        ("window_neck_mm", win_t), ("cavity_max_dim_mm", l_max),
    ) if v is None or v <= 0.0]
    if miss:
        return _skip("acoustics.cavity_validity", miss)
    temp_c = _num(ctx, "air_temp_c", DEFAULT_TEMP_C) or DEFAULT_TEMP_C
    g_m = _aperture_conductivity_m(win_a, win_t)
    f_hz = _helmholtz_hz(vol, g_m, temp_c)
    c_mm_s = _speed_of_sound(temp_c) * 1000.0
    quarter_wave_mm = (c_mm_s / f_hz) / 4.0
    ratio = l_max / quarter_wave_mm
    passed = ratio <= 1.0
    svg = _VIS.validity_svg(ctx, l_max_mm=l_max, quarter_wave_mm=quarter_wave_mm, ratio=ratio, ok=passed)
    return Verdict(
        gate="acoustics.cavity_validity",
        passed=passed,
        measured=round(ratio, 3),
        limit=1.0,
        comparator="<=",
        units="L/(lambda/4)",
        detail=f"chamber {l_max:.1f} mm vs lambda/4 {quarter_wave_mm:.1f} mm at {f_hz:.1f} Hz (ratio {ratio:.2f} <= 1.00)",
        evidence=[svg],
    )


@gate(
    id="acoustics.helmholtz_pitch",
    title="Closed-hole Helmholtz resonance matches target fundamental pitch",
    claims=["acoustics", "pitch", "frequency", "whistle", "ocarina", "resonance"],
    tier=Tier.INSTANT,
    basis="sourced",
    settles="helmholtz pitch",
    needs=["acoustics.cavity_validity"],
    negative_control=NegativeControl(
        fixture="selftest/bad_acoustics.py:tiny_cavity_too_high",
        note="halving cavity volume raises resonance +41%, outside the +/-5% pitch band",
    ),
)
def helmholtz_pitch(ctx: GateContext) -> Verdict:
    vol = _num(ctx, "cavity_volume_mm3")
    win_a = _num(ctx, "window_area_mm2")
    win_t = _num(ctx, "window_neck_mm")
    target = _num(ctx, "target_pitch_hz")
    miss = [k for k, v in (
        ("cavity_volume_mm3", vol), ("window_area_mm2", win_a),
        ("window_neck_mm", win_t), ("target_pitch_hz", target),
    ) if v is None or v <= 0.0]
    if miss:
        return _skip("acoustics.helmholtz_pitch", miss)
    temp_c = _num(ctx, "air_temp_c", DEFAULT_TEMP_C) or DEFAULT_TEMP_C
    tol_pct = _num(ctx, "pitch_tol_pct", DEFAULT_PITCH_TOL_PCT) or DEFAULT_PITCH_TOL_PCT
    f_lo = _num(ctx, "target_pitch_min_hz")
    f_hi = _num(ctx, "target_pitch_max_hz")
    if f_lo is None:
        f_lo = target * (1.0 - tol_pct / 100.0)
    if f_hi is None:
        f_hi = target * (1.0 + tol_pct / 100.0)
    g_m = _aperture_conductivity_m(win_a, win_t)
    f_pred = _helmholtz_hz(vol, g_m, temp_c)
    err_pct = abs(f_pred - target) / target * 100.0
    passed = f_lo <= f_pred <= f_hi
    svg = _VIS.pitch_spectrum_svg(
        ctx, f_pred=f_pred, f_target=target, f_lo=f_lo, f_hi=f_hi,
        vol_cm3=vol / 1000.0, win_mm2=win_a, ok=passed,
    )
    return Verdict(
        gate="acoustics.helmholtz_pitch",
        passed=passed,
        measured=round(err_pct, 2),
        limit=round(tol_pct, 2),
        comparator="<=",
        units="% pitch error",
        detail=f"predicted {f_pred:.1f} Hz vs {target:.1f} Hz target ({f_lo:.1f}..{f_hi:.1f} Hz, error {err_pct:.2f}%)",
        evidence=[svg],
    )


@gate(
    id="acoustics.duet_interval",
    title="Open vs closed tone-hole interval hits target semitone shift",
    claims=["acoustics", "interval", "whistle", "ocarina", "duet"],
    tier=Tier.INSTANT,
    basis="sourced",
    settles="two-note interval",
    needs=["acoustics.cavity_validity"],
    negative_control=NegativeControl(
        fixture="selftest/bad_acoustics.py:oversized_thumb_hole",
        note="oversized 120 mm^2 thumb hole pushes pitch shift far above 2.0 +/- 0.5 semitones",
    ),
)
def duet_interval(ctx: GateContext) -> Verdict:
    vol = _num(ctx, "cavity_volume_mm3")
    win_a = _num(ctx, "window_area_mm2")
    win_t = _num(ctx, "window_neck_mm")
    th_a = _num(ctx, "thumb_hole_area_mm2")
    th_t = _num(ctx, "thumb_hole_neck_mm")
    target_st = _num(ctx, "target_interval_st")
    miss = [k for k, v in (
        ("cavity_volume_mm3", vol), ("window_area_mm2", win_a), ("window_neck_mm", win_t),
        ("thumb_hole_area_mm2", th_a), ("thumb_hole_neck_mm", th_t),
        ("target_interval_st", target_st),
    ) if v is None or v <= 0.0]
    if miss:
        return _skip("acoustics.duet_interval", miss)
    temp_c = _num(ctx, "air_temp_c", DEFAULT_TEMP_C) or DEFAULT_TEMP_C
    tol_st = _num(ctx, "interval_tol_st", DEFAULT_INTERVAL_TOL_ST) or DEFAULT_INTERVAL_TOL_ST
    g_closed = _aperture_conductivity_m(win_a, win_t)
    g_open = g_closed + _aperture_conductivity_m(th_a, th_t)
    f_low = _helmholtz_hz(vol, g_closed, temp_c)
    f_high = _helmholtz_hz(vol, g_open, temp_c)
    interval_st = 12.0 * math.log2(f_high / f_low)
    err_st = abs(interval_st - target_st)
    passed = err_st <= tol_st
    svg = _VIS.duet_interval_svg(
        ctx, f_low=f_low, f_high=f_high, interval_st=interval_st,
        st_lo=target_st - tol_st, st_hi=target_st + tol_st, ok=passed,
    )
    return Verdict(
        gate="acoustics.duet_interval",
        passed=passed,
        measured=round(err_st, 3),
        limit=round(tol_st, 3),
        comparator="<=",
        units="semitones error",
        detail=f"closed {f_low:.1f} Hz -> open {f_high:.1f} Hz = {interval_st:.2f} st vs {target_st:.2f} +/- {tol_st:.2f} st",
        evidence=[svg],
    )


@gate(
    id="acoustics.blow_pressure",
    title="Jet sounding mouth pressure stays within comfortable breath band",
    claims=["acoustics", "breathability", "ergonomics", "whistle"],
    tier=Tier.INSTANT,
    basis="sourced",
    settles="blowing pressure",
    needs=["acoustics.cavity_validity"],
    negative_control=NegativeControl(
        fixture="selftest/bad_acoustics.py:tall_cutup_hard_to_blow",
        note="22 mm cut-up requires >1,000 Pa jet pressure, exceeding gentle breath ceiling",
    ),
)
def blow_pressure(ctx: GateContext) -> Verdict:
    vol = _num(ctx, "cavity_volume_mm3")
    win_a = _num(ctx, "window_area_mm2")
    win_t = _num(ctx, "window_neck_mm")
    cut_up = _num(ctx, "cut_up_mm")
    p_max = _num(ctx, "blow_pressure_max_pa")
    miss = [k for k, v in (
        ("cavity_volume_mm3", vol), ("window_area_mm2", win_a),
        ("window_neck_mm", win_t), ("cut_up_mm", cut_up),
        ("blow_pressure_max_pa", p_max),
    ) if v is None or v <= 0.0]
    if miss:
        return _skip("acoustics.blow_pressure", miss)
    p_min = _num(ctx, "blow_pressure_min_pa", 0.0) or 0.0
    temp_c = _num(ctx, "air_temp_c", DEFAULT_TEMP_C) or DEFAULT_TEMP_C
    st = _num(ctx, "strouhal_number", DEFAULT_STROUHAL) or DEFAULT_STROUHAL
    f_hz = _helmholtz_hz(vol, _aperture_conductivity_m(win_a, win_t), temp_c)
    u_jet = f_hz * (cut_up * 1e-3) / st
    p_pa = 0.5 * RHO_AIR_KG_M3 * (u_jet ** 2)
    passed = p_min <= p_pa <= p_max
    svg = _VIS.blow_pressure_svg(
        ctx, f_hz=f_hz, cut_up_mm=cut_up, st=st, p_pa=p_pa,
        p_min=p_min, p_max=p_max, ok=passed,
    )
    return Verdict(
        gate="acoustics.blow_pressure",
        passed=passed,
        measured=round(p_pa, 1),
        limit=round(p_max, 1),
        comparator="<=",
        units="Pa",
        detail=f"{p_pa:.1f} Pa at {f_hz:.1f} Hz (cut-up {cut_up:.1f} mm, St {st:.2f}) vs {p_min:.0f}..{p_max:.0f} Pa band",
        evidence=[svg],
    )
