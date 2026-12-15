# SPDX-License-Identifier: Apache-2.0
"""Sealed negative controls for acoustics-wind (baseline.json only, never host ctx.params)."""
from __future__ import annotations

import dataclasses
import json
import os
from typing import Any

_BASE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baseline.json")


def _base() -> dict[str, Any]:
    with open(_BASE_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _with(ctx: Any, **overrides: Any) -> Any:
    params = _base()
    params.update(overrides)
    return dataclasses.replace(ctx, params=params)


def tiny_cavity_too_high(ctx: Any) -> Any:
    """Halving cavity volume raises pitch by ~sqrt(2) (+41%), well past the +/-5% band."""
    return _with(ctx, cavity_volume_mm3=65000.0)


def oversized_thumb_hole(ctx: Any) -> Any:
    """Enlarging the thumb hole to 120 mm^2 pushes the duet interval far above 2.0 +/- 0.5 st."""
    return _with(ctx, thumb_hole_area_mm2=120.0)


def tall_cutup_hard_to_blow(ctx: Any) -> Any:
    """A 22 mm cut-up requires >1,000 Pa jet pressure, exceeding a child's gentle blow ceiling."""
    return _with(ctx, cut_up_mm=22.0)


def non_compact_chamber(ctx: Any) -> Any:
    """A 320 mm chamber exceeds lambda/4 at 355 Hz (~243 mm), invalidating lumped Helmholtz."""
    return _with(ctx, cavity_max_dim_mm=320.0)
