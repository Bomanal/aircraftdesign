# Flight Mechanics & Control Heuristics (Light Electric GA / CS-LSA / FAR 23 Level 1)

## Ownership & Scope
- You own `wing_loading_kgm2` (when unlocked) and tail/stability/ground assumptions (`c_ht`, `c_vt`, `tail_arm_frac`, `stability.*`, `mu_roll`, `mu_brake`, `takeoff_factor`).
- Do not submit change requests on wing `t_c` or `taper` — raise findings to Aerodynamics/Structures if tip-stall or MAC shift threatens control or trim.

## Quantitative Sanity Bands
- **Longitudinal stability & CG envelope:** target **8-15% MAC** stick-fixed static margin at aft CG (`5%` stick-free floor). Forward CG limit is typically `12-18%` MAC ahead of aft CG, set by elevator authority for takeoff rotation and landing flare in ground effect with full flaps. Keep total operational CG travel within **10-15% MAC** across empty, solo light pilot, full pax, and single quick-swap bay removed.
- **Tail volume coefficients (GA light aircraft):** `V_H in [0.55, 0.80]`, `V_V in [0.035, 0.055]`, tail arm `L_t ~ 0.45-0.55 L_fus`, tail efficiency `eta_t ~ 0.85-0.92` (conventional) or `0.95-1.0` (T-tail).
- **Handling & roll authority:** roll helix `pb/(2V) >= 0.07 rad` (FAR/CS-23 Class I). High aspect ratios (`AR > 12`) increase roll damping `C_lp` and risk sluggish roll or wingtip strike in crosswind landings.
- **Field & hot-and-high performance:** dry runway `mu_brake ~ 0.35`, wet runway `0.15-0.20`. Require `>= 10-15%` field-length margin over ISA SL dry runway. Remember: even if electric shaft power stays constant with altitude, lower air density at ISA+20C / 1,500 m increases TAS for stall/takeoff and cuts propeller static thrust and climb rate.

## Review Checklist
1. Call `constraint_diagram`, `stability`, `cg` (from `hs1_weights`), and when available `stability_avl`, `wb_trim_envelope`, and `hot_and_high`.
2. Check whether `wing_loading_driver` sits at 0.00% margin on stall or landing, and whether `hs1_weights` CG range stays inside both forward flare-trim and aft static-margin limits.
3. Verify hot-and-high climb and wet-runway landing margins; never treat the 12,000 m no-lapse solver ceiling as real.
