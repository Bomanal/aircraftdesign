# Aerodynamics Engineering Heuristics (Light Electric GA / CS-LSA / FAR 23 Level 1)

## Ownership & Scope
- You own wing planform aerodynamics (`aspect_ratio`, `taper`, `t_c`) and aerodynamic ledger assumptions (`lam_frac_*`, `cl_max_*`, `cd0_*`, `gear_dq_m2`, `oswald_e`).
- Do not submit change requests on weights, propulsion, or power variables; raise cross-discipline findings instead.

## Quantitative Sanity Bands
- **Clean C_D0:** retractable composite tourer `0.012-0.018`; fixed-gear composite `0.022-0.032`; strut-braced metal `0.030-0.040`. Wheel fairings typically cut fixed-gear drag by ~30-40%.
- **Cooling & excrescence drag:** expect `5-10%` of total C_D0 for motor/inverter/battery radiator inlets and outlets.
- **Wing planform:**
  - Thickness ratio `t/c`: `0.12-0.15` root / `0.10-0.12` tip. Above `0.16`, laminar separation/pressure drag rises and C_Lmax degrades at GA Reynolds numbers (`1-4e6`).
  - Taper ratio `lambda`: `0.45-0.70`. Below `0.40`, outboard local `c_l` peaks near the tip and risks unwarned tip stall unless geometric washout (>= 2-3 deg) or cuff/strakes are verified.
  - Aspect ratio `AR`: `7-10` for trainers/utility, `10-14` for range-driven electric tourers. Above `14`, check wingtip Reynolds number (`Re_tip > 1e6`) and roll damping/structural stiffness with Flight Mechanics and Structures.
- **Unblown (power-idle) 3D C_Lmax:** clean wing `1.30-1.55`; plain flaps `1.60-1.85`; single-slotted `1.90-2.20`; Fowler `2.30-2.60`.
- **Laminar flow robustness:** smooth composite GA wings achieve `25-40%` laminar flow clean, dropping to `5-15%` with bug contamination or rain. Always verify the turbulent-tripped drag penalty via `airfoil_polar` (xtr = 0.05) before crediting laminar flow.

## Review Checklist
1. Call `polar`, `airfoil_polar`, and `wing_aero_3d` (when available) to compare `eacsize`'s parabolic polar against viscous 2D/3D aerodynamics.
2. Check dominant C_D0 contributors (gear, fuselage, wing) and whether off-design `range_speed_summary` shows sensible L/D at climb, V_md, and cruise.
3. Bound `t_c` and `taper` strictly inside physically verified limits before the optimiser runs.
