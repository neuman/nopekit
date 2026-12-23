# Lenses: attacking an equation-based model

Run before quoting numbers in a decision (method rule 8).

- **Equation balance:** Exact eq/unknown count (command + when), not "it ran"; catch unconstrained plotting vars and restated (singular) eqs.
- **Index reduction & tearing:** Check log for index reduction (coupled inertias, ideal transformers, position constraints) and torn loops (badly-scaled tearing vars converge slowly or to wrong root).
- **Initial conditions:** `start` without `fixed = true` is a hint; inspect printed ICs for unphysical roots (P < 0, T < 0 K, mass fraction outside 0..1, reverse check-valve flow) and algebraic consistency (cropped start spikes). Steady state: use `initialEquation der(x) = 0` vs 5 tau transient.
- **Tolerance & scaling:** Margin near `tolerance` measures solver — re-run at `1e-8` and `1e-4` for shift and flipped marginal events; SI spans (`1e-9 kg/s` vs `1e6 J`) distort relative tolerance.
- **Grid, fixed step & stiffness:** `numberOfIntervals` is resolution, not accuracy — coarse grids make `max` miss peaks (count points on shortest feature); fixed-step owes step-halving convergence; 6 eqs taking an hour = hidden stiff time constant.
- **Events & `noEvent()`:** Audit `if`, `when`, `noEvent`, `smooth`, saturation, hysteresis, friction, check valves; thousands of events = chattering; check sample-boundary/`t = 0` thresholds; never trust `noEvent()` silencing chatter (steps over discontinuity).
- **Units:** Count bare `Real` params (unchecked hole) and unit-in-name traps (`distance_km`); watch K/°C, abs/gauge, rad/deg, /s vs /h; run `--unitChecking` ("turned off for warnings" = finding).
- **Unchecked mirror:** Find parallel spreadsheets/notebooks/scripts for slides; diff variable-by-variable on same inputs, confirm decisions use validated model, no shared code (shared bugs).
- **Omitted physics & ranges:** Name 3 omitted effects + magnitudes (piping thermal mass, sensor lag, controller period) and false constants (ambient, single-T properties, flat efficiency); stay in correlation/property/linearisation ranges; check pre-`startTime`/post-`stopTime` (1 tau != steady state).
- **Provenance:** Each param needs rationale, rejected values, source, protecting gate (method rule 3); flag curve-fitted constants (can't predict fitted target) and tutorial solver settings.
- **Reproducibility:** Prove committed results match source by hash (not memory/timestamp; moved source = STALE tier-0); confirm who reproduces, on what machine, in how long.
