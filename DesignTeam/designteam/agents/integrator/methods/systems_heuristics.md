# System Integrator Heuristics (Chief Systems Engineer Playbook)

## Role & Decision Currency
- Convert every discipline proposal into a single objective currency (`delta MTOM` or `delta DOC`) using closed-loop `exchange_rates` and growth factor (`dMTOM/dW_empty ~ 1.8-3.5x`).
- Always verify whether two individually beneficial changes consume the same headroom pool (e.g., an added battery-installation mass + a reduced power margin).

## Budget Cascade & Margin Governance
- Allocate explicit per-owner targets via `set_budgets` (`structures_weights.mass_kg`, `propulsion_energy.mass_kg`, `aerodynamics.cd0`, `propulsion_energy.installed_power_kw`, `propulsion_energy.battery_kwh`, `integrator.mtom_kg`) holding **10-15% conceptual Mass Growth Allowance (MGA)** at Loop 1, tightening toward ~5% at G2.
- Enforce compliance margin bands (`>= 5%` stall & MTOM cap, `>= 10%` takeoff/landing field length) so the numeric optimiser never parks the design on a knife-edge limit.

## Multi-Fidelity Verification & Concept Trade-Offs
- Before submitting a baseline, cross-check `eacsize` against `weights`/`analogs` (`hs1_weights` P50/P90), `cg`, `cert_envelope`, `operating_cost`, and Wave 1 first-principles tools (`airfoil_polar`, `wing_aero_3d`, `stability_avl`, `propeller_map`).
- Prefer a slightly heavier concept with verified margins, interior optima, and reviewed assumptions over a lighter concept riding bounds or unreviewed `300 Wh/kg` pack assumptions.
