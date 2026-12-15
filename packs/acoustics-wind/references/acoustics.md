# Acoustic references

- **Helmholtz resonance (Rayleigh 1877; Chanaud 1994):**
  `f = (c / (2 * pi)) * sqrt(G / V)`, where acoustic conductivity `G = sum(A_i / L_eff,i)`
  and `L_eff,i = t_i + 0.85 * d_eq,i` with `d_eq,i = sqrt(4 * A_i / pi)`.
- **Edge-tone jet coupling (Fletcher & Rossing 1998, Ch. 16):**
  `u_jet = f * cut_up / St` (typical `St = 0.20` for vessel whistles), mouth gauge pressure
  `P_mouth = 0.5 * rho * u_jet^2`.
- **Compactness validity:** Lumped Helmholtz assumption holds when `L_max < lambda / 4`,
  where `lambda = c / f`.
