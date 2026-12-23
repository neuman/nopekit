# Lenses: attacking a drag area before building

Passing guards prove equations solved well, not right equations or body.

- **Surface, scale & omissions:** `sha256` pins the file, not current design, mm-vs-m scale, or rider pose; name omissions (mirrors, cables, number plate, helmet shape) in claim.
- **Meshing & wheels:** Inspect body patches, not just face errors — snappyHexMesh closes sub-cell gaps and erases thin mudguards; still wheels on moving ground != turning wheels.
- **Stream, yaw, ground & turbulence:** Match `aero_u_inf_m_s` (Re/wall layers shift); few m/s crosswind adds yaw drag; moving road != tunnel floor; tutorial `0/` `k`/`omega` are choices, not data.
- **Wake & blockage:** Outlet in wake forces fixed pressure (`aero.domain` asks 15 H — check wake images); bbox frontal area = upper bound; real tunnels need blockage correction.
- **Layers & caps:** Check rear-half layer coverage (separation zone); `aero.mesh_quality` fails hit caps, but unhit caps still stop local refinement.
- **Mesh ladder & parity:** `aero.mesh_independence` needs monotone convergence + order >= 0.95 (above formal: formal band x 3); 3 meshes = min (4th tests band); collapsed layers (y+/coverage) break parity.
- **Shedding & drift:** Steady solvers on shedding oscillate forever (`U_I` = half-swing; short windows bias mean); mean drifts while `U_I` looks small (motorBike L0: +0.59% drift vs 0.27% `U_I`).
- **Scope:** Top speed, fuel, or range need rolling resistance, power, drive cycle — not CdA alone; one run = one speed.
- **Independent check:** Compare k-omega SST vs k-epsilon, Spalart-Allmaras, other code, or tunnel (20% gap = finding); OpenFOAM motorBike (`Cd 0.41`, `0.75 m^2` -> `0.304 m^2` CdA) is same-code.
