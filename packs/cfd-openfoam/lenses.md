# Lenses: attacking a CFD result before building

Converged, mesh-independent runs prove equations solved well, not right equations.

- **Regime & length:** Check laminar assumption and `cfd_length_m` (duct width vs hydraulic diameter, body length vs frontal width shifts Re several-fold); name the length.
- **Compressibility, unsteadiness & physics:** Mach < 0.3 keeps density shift <~5%, but fan tips/nozzles/leaks can exceed it; steady solvers on shedding (cylinder Re > ~47) give unreal states or cycling residuals; isothermal omits gravity, buoyancy, heat.
- **Geometry, scale, omissions & 2D:** Hand-typed `blockMeshDict`, mm-vs-m STL (1000x length = 1000x Re), or stale exports solve wrong body; name omissions (fillets, grille, gasket lip, cable bundle); 2D = infinitely wide (no end effects/secondary flow).
- **Boundaries:** Uniform inlet in short duct adds entrance drop; outlet in recirculation forces accepted backflow; fixed fan inlet flow hides whether fan beats resistance.
- **Fake convergence:** `cfd.converged` checks targets vs `endTime` (`endTime` hit = unconverged) and quantity steadiness (residuals only track imbalance); `1e-2` passes moving solutions.
- **Mesh & quality:** `cfd.mesh_independence` refines twice via Richardson extrapolation (Celik et al. 2008); refining a mesh missing thin features (wall BL, step shear layer, fin-wall gap) refines the miss; check `cfd.mesh_quality` (skewness < 4 can still be poor).
- **Definitions & reductions:** Static vs total p; incompressible `p` is kinematic (`m^2/s^2`, x density for Pa); Cd needs explicit area (frontal/plan/wetted) and velocity; peak vs mean T differ by tens of degrees.
- **External check:** Finer-mesh agreement proves mesh, not model — check vs `fluids-analytic`, benchmarks, measurements, or project validation case (stronger than pack's laminar channel).
