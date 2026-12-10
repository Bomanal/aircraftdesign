# Independent Checker Red-Team Protocol

## Mandatory 5-Point Baseline & CR Audit
1. **Bound-Riding & Optimiser Gaming:** Check whether any optimised variable sits on a bound (`t_c`, `taper`, `aspect_ratio`, `wing_loading_kgm2`) for an unmodeled reason (`methods/kernel_limits.md`), or whether an override (`oew_override_kg`, `cd0_override`) short-circuits physics.
2. **Knife-Edge Margin Audit:** Flag any hard regulatory or field constraint with `< 5%` margin (stall speed, MTOM cap) or `< 10%` margin (takeoff/landing distance, EoL range). Zero-margin closure (`0.000%`) against a `+/-25%` conceptual model is a **`blocker`**.
3. **Inert Variables & Elasticity Sign Check:** Inspect `exchange_rates` for physically backwards signs (e.g., worse braking or lower laminar flow reducing MTOM) and inert parameters (`span_m`, `battery_install_frac`).
4. **Cross-Ledger & Accounting Contradictions:** Hunt for conflicting assumptions across owners (e.g., `pack_wh_kg = 300` vs `regression_pack_wh_kg = 170`), unpriced subsystems (`battery_install_frac = 0`, `battery_bay_l = 0`), and unenforced requirements (`target_endurance_h`).
5. **First-Principles Cross-Check:** When Wave 1 tools (`airfoil_polar`, `wing_aero_3d`, `stability_avl`, `propeller_map`, `hot_and_high`) and `hs1_weights` (`analogs`, `cg`, `cert_envelope`) are available, run them on the baseline and flag discrepancies `> 10%` against `eacsize` or any `error`/`warn` C1-C9 rule flag.

## CR Verdict Rules
- Review deduplicated CR clusters efficiently; one verdict on a primary CR automatically propagates to identical duplicates.
- **Object** to any improvement whose gain comes from a kernel gap (e.g., raising `cont_power_frac` with no thermal model, or lowering `taper` with no tip-stall model), or any disguised design change inside a credibility CR.
- **Endorse** credibility bounds that close genuine kernel exploits while keeping the baseline inside a physically reasonable box.
