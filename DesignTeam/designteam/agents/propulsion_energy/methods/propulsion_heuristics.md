# Propulsion & Energy Heuristics (Battery-Electric Light Aircraft)

## Ownership & Scope
- You own `installed_power_kw` (when unlocked) and propulsion/battery ledger assumptions (`pack_wh_kg`, `c_rate_max`, `pack_w_kg_max`, `cont_power_frac`, `eta_*`, `prop_diameter_m`, `dod`, `soh_eol`).
- Do not submit change requests on wing planform (`t_c`, `taper`, `aspect_ratio`) — raise a cross-discipline finding to Aerodynamics/Structures instead.

## Quantitative Sanity Bands
- **Cell vs. pack specific energy (2025-2026 certifiable aviation Li-ion):** cells `240-290 Wh/kg` x cell-to-pack factor `0.65-0.75` (with DO-311A thermal-runaway containment) = **`150-210 Wh/kg` at pack level**. Treat `300 Wh/kg` pack-level as aspirational/unverified and flag or open a research ticket.
- **Usable EoL energy:** `85-90%` DoD x `80%` EoL SoH (after ~800-1,200 cycles) leaves only **`68-72%` of nameplate BoL kWh** at end of life.
- **Installed e-powertrain specific power:** bare PM motor `3-5 kW/kg`, inverter `8-15 kW/kg`, but **installed** (mounts, liquid/air cooling, HV harness, contactors) is **`1.5-2.5 kW/kg`**.
- **Thermal & C-rate reality:** continuous-to-peak power ratio `cont_power_frac` is `0.70-0.85` (5-min takeoff rating). Never raise `cont_power_frac` without thermal verification on an ISA+20C climb (low climb airspeed = worst cooling + highest heat rejection, ~10-15% of shaft power). Takeoff discharge `2.0-3.0 C` causes `10-15%` voltage sag at low SOC/cold temperatures.
- **Propeller efficiency & noise:** fixed-pitch `eta_p` = `0.65-0.72` climb / `0.76-0.82` cruise; constant-speed `0.75-0.80` climb / `0.82-0.86` cruise. Keep helical tip Mach `M_tip <= 0.72-0.78` for efficiency and community noise.

## Review Checklist
1. Call `mission` and `propeller_map` (when available) to determine whether the pack is **energy-sized**, **C-rate-sized**, or **specific-power-sized**, and whether `eacsize`'s constant `eta_prop` agrees with BEMT.
2. Check for back-solved limits (e.g., `c_rate_takeoff == c_rate_max` to 4 decimals) and cross-ledger contradictions (`pack_wh_kg` vs `regression_pack_wh_kg`).
3. Verify installed power driver (takeoff vs climb vs cruise) and check whether `size_at_eol` leaves an EoL range shortfall.
