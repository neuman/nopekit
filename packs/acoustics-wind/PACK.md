# acoustics-wind

Closed-form acoustic falsifiers for vessel whistles, ocarinas, and Helmholtz cavity
resonators — zero external dependencies, deterministic SVG visual evidence on every run.

## Gates

| Gate | Basis | What it checks | Visual evidence |
|---|---|---|---|
| `acoustics.helmholtz_pitch` | `sourced` | Closed-hole cavity resonance frequency (Hz) against target band using Rayleigh/Chanaud end-corrected Helmholtz acoustics | `acoustics-helmholtz-pitch.svg` |
| `acoustics.duet_interval` | `sourced` | Two-note semitone interval with tone/thumb hole open vs closed | `acoustics-duet-interval.svg` |
| `acoustics.blow_pressure` | `sourced` | Jet sounding mouth pressure (Pa) from Fletcher & Rossing Strouhal coupling | `acoustics-blow-pressure.svg` |
| `acoustics.cavity_validity` | `sourced` | Acoustic compactness guard (`cavity_max_dim_mm <= lambda / 4`, physical signs and ratios) | `acoustics-cavity-validity.svg` |

## Expected model keys

- `cavity_volume_mm3`: internal air cavity volume (mm³)
- `window_area_mm2`: sounding window (labium aperture) area (mm²)
- `window_neck_mm`: effective wall thickness at the sounding window (mm)
- `thumb_hole_area_mm2`: optional tone/thumb hole area (mm²) for two-note whistles
- `thumb_hole_neck_mm`: wall thickness at the tone/thumb hole (mm)
- `cut_up_mm`: windway exit to labium edge distance (mm)
- `cavity_max_dim_mm`: largest internal cavity dimension (mm)
- `target_pitch_hz` + `pitch_tol_pct` (or `target_pitch_min_hz` / `target_pitch_max_hz`)
- `target_interval_st` + `interval_tol_st` (for `acoustics.duet_interval`)
- `blow_pressure_max_pa` (and optional `blow_pressure_min_pa`)

## What this pack cannot settle

- **Real printed pitch under breath pressure:** Blowing harder sharpens a flue/vessel whistle by 20–60 cents, and windway stringing or rough labium edges can mute oscillation altogether. Always record a physical tuner reading on the built article.
- **Higher-order bore modes or non-compact chambers:** Once internal length approaches `lambda / 4` (guarded by `acoustics.cavity_validity`), lumped Helmholtz theory breaks down; use a 1D/3D acoustic solver such as INRIA's `openwind` or Elmer FEM.
- **Timbre, loudness, or psychoacoustic realism:** Only fundamental frequency, semitone interval, and nominal jet pressure are checked here.
