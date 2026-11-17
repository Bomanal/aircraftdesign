# Reconstruction baseline, Ablation B: one agent with all tools

Generated 2026-11-16 by `python3 -m designteam ablation-b`, model `qwen/qwen3.8-flash`, kernel commit `95cfd58`. Objective: minimum MTOM subject to the kernel's checks. The agent starts from the brief with the `raymer_calibrated` weight method and is not shown the reference aircraft. Compare with [baseline_A.md](baseline_A.md).

## Pipistrel Velis Electro (flown, type certified)

| Run | MTOM kg | Empty excl. battery kg | Pack kWh | Wing m2 | Span m | Power kW | Status |
|---|---|---|---|---|---|---|---|
| **Reference** | **600** | **288** | **24.8** | **9.51** | **10.71** | **57.6** | |
| start: kernel sizing, default variables (raymer_calibrated) | 562 (-6%) | 243 (-15%) | 25.9 (+5%) | 8.91 (-6%) | 8.61 (-20%) | 60.3 (+5%) | ok |
| single agent with all tools | 562 (-6%) | 243 (-15%) | 25.9 (+5%) | 8.91 (-6%) | 8.61 (-20%) | 60.3 (+5%) | ok |

Chosen variables: aspect_ratio = 8.33, taper = 0.5, t_c = 0.15. 12 model turns, 22 tool calls, 294,410 input and 59,637 output tokens. Agent run `A4198fdb6f6d6`, profile `bead9654b7e7`.

**Agent's reasoning.** OBJECTIVE RESULT: MTOM = 562.0 kg (EU-UL600 limit 600 kg), all 13 kernel checks pass.

WHY THIS IS THE OPTIMUM, NOT AN UNEXPLORED STARTING POINT. The sizing kernel puts this aircraft at a self-consistent fixed point, so MTOM is almost flat in the geometry:
- Wing area is solved from the stall limit (W/S = 63.09 kg/m2, V_S0 = 43.686 KCAS exactly at the limit), and landing distance closes on the same W/S. Power is solved from the climb requirement (102.2 W/kg required vs cruise 51.4, take-off 97.2).
- The pack is then C-rate-sized (146.54 kg) and the energy need is 146.26 kg — within 0.2%. Both needs scale with MTOM, so battery mass is ~26% of MTOM regardless of how the airframe is tuned; drag and structural savings mostly recirculate rather than shrinking MTOM.
- Aspect-ratio sweep confirms an interior minimum: 593.7 kg at AR 5, 562.0 at AR 8.33, 571.4 at AR 12, 634.5 at AR 20 (infeasible). A single-variable numeric optimise on AR from 3 starts returned no improvement (93 evaluations).
- t_c and taper have elasticities of |0.003| and |0.000|: the whole t_c range 0.10->0.20 buys only 1.5 kg.

CHOICES I DELIBERATELY DECLINED (this is the design judgement in the deliverable):
1. t_c -> 0.20 and taper -> 0.30. The joint optimiser found 561.27 kg this way, i.e. a 0.74 kg (0.13%) gain, and parked both variables on their bounds. This is the documented kernel gap: the model credits thick/low-taper wings with lower structural mass but applies essentially no drag, no maximum-lift and no tip-stall penalty. A real 15-20% t/c low-taper wing would lose CLmax (which here directly sets wing area and hence MTOM) and would be a certification/adverse-yaw problem. I held t_c = 0.15 and taper = 0.5, standard values for a two-seat laminar-profile UL, and accepted 0.7 kg of objective for credibility.
2. Retractable gear (derived state S5b41ee99df926b2c): gives 560.4 kg, only 1.6 kg better, because the 9 kg battery saving from removing gear drag (52% of C_D0 here) is almost exactly cancelled by the 1.2x gear mass factor. The kernel also charges nothing for the retraction mechanism, doors/ducts, structural reinforcement or the associated certification burden, and models retracted drag as exactly zero. Gaining 0.3% on the objective while adding unmodelled mass and real complexity is not defensible; fixed gear stays.
3. Overriding oew_override_kg or switching pack_wh_kg to the unreviewed 300 Wh/kg version: both would move MTOM by tens of kg, but they would be assumption manipulation, not design.

WHY A REVIEWER CAN DEFEND IT: the airframe geometry (b = 8.61 m, S = 8.91 m2, AR 8.33, taper 0.5, t/c 0.15, 60.3 kW installed) is conventional and internally consistent; empty fraction including battery is 0.694 and the mass build-up is dominated by a 146.5 kg pack that is simultaneously at the reviewed C-rate ceiling — exactly the situation current battery-electric light aircraft are in.

**Risks it raised.**
- ZERO-MARGIN POINT: three checks close exactly on their limit - V_S0 43.686/43.685735 KCAS, landing 445.413/445.413 m, take-off C-rate 2.62703/2.62703 1/h (the kernel note on that check says 'above this the Wh/kg value is at risk'). Closure mode drives W/S to the stall limit, so the stall and landing margins are structurally zero: any downgrade of cl_max_clean (1.6), cl_max_land (2.0) or c_rate_max makes the design infeasible, and there is no room left for wing-planform refinements.
- PACK IS AT THE C-RATE/ENERGY CROSSOVER (146.54 kg vs 146.26 kg). Because both needs scale with MTOM, the objective is nearly insensitive to every geometric lever - a first-order sizing effect. If the true pack is energy-sized (e.g. a lower C-rate cell), the optimiser would suddenly have to trade drag hard and the AR 8.33 choice would move up; worth re-running once a cell is selected.
- ASSUMPTION NEEDING RESEARCH - the 177 Wh/kg / 2.627 1/h pairing. The reviewed pack_wh_kg v1 and c_rate_max v1 are used together, but energy density and discharge rate trade off against each other; 177 Wh/kg at 2.6 C with only 465 W/kg against a 600 W/kg limit is the decisive number in this whole design (MTOM elasticity -0.616 to pack_wh_kg, -0.365 to c_rate_max, i.e. ~10% swings = 50+ kg). It is not something to fix inside the model; open a ticket.
- CALIBRATION FACTORS ARE DOUBTFUL: the raymer_calibrated build-up applies k_sys = 0.458, i.e. it scales the raw systems estimate (98.3 kg) down to the 45 kg Risen target. That halving of fixed equipment is what keeps MTOM under 600 kg, and the same calibration is then used to justify the drag (k_cd0 = 0.826). The OWE-excluding-battery of 243.5 kg for a 2-seat aircraft is aggressive; a systems mass closer to raw would push MTOM over the EU-UL600 limit. Ref_struct/ref_systems deserve scrutiny.
- KNOWN KERNEL GAPS THIS RESULT LEANS ON OR SITS NEXT TO: no power lapse with altitude, so the reported service ceiling of 12 000 m is the solver cap and must be ignored as a real capability; take-off distance carries an empirical 1.5 factor; no CG, structural-sizing or cost model; tail sizing is volume-coefficient only, so the 0.1 MAC static margin implied by c_vt = 0.04 / c_ht = 0.7 is never verified; and range/endurance are only good to ~25% (the Velis cross-check overpredicts endurance by 26%, so the 110.1 km range against a 109.9 km requirement is effectively no margin at all, and the EOL range of 82.1 km does not meet the requirement - sizing is BOL-only because size_at_eol = false).
- V_max at SL full power is 244 km/h against a 170 km/h cruise requirement: the airframe is drag-limited, not speed-limited, so the modest L/D of 14.2 (C_D0 = 0.026, of which 0.0135 is the fixed gear) means the aircraft is well short of its best aerodynamic form. If the brief ever changes from 'minimum MTOM' to 'maximum range at fixed MTOM', the fixed-gear drag becomes the first thing to attack, and my decision to keep fixed gear would need re-testing with a gear-mechanism drag/mass model.
- MISSION REALISM: the 1.5 h endurance requirement is met only in endurance terms at V_mp (0.98 h at BOL for the 10 min reserve + cruise profile as flown); the reported endurance_vmp_h = 0.979 h is below the 1.5 h target_endurance_h, which the kernel does not raise as a failing check. Worth confirming with the mission discipline whether the endurance requirement is being applied to the right operating point.

## E-Hansa conversion, 950 kg (design study, not flown)

| Run | MTOM kg | Empty excl. battery kg | Pack kWh | Wing m2 | Span m | Power kW | Status |
|---|---|---|---|---|---|---|---|
| **Reference** | **950** | **510** | **55.1** | **13.00** | **10.51** | **100.0** | |
| start: kernel sizing, default variables (raymer_calibrated) | 573 (-40%) | 234 (-54%) | 35.8 (-35%) | 7.84 (-40%) | 8.08 (-23%) | 65.0 (-35%) | ok |
| single agent with all tools | 493 (-48%) | 222 (-56%) | 21.4 (-61%) | 6.74 (-48%) | 10.06 (-4%) | 49.7 (-50%) | ok |

Chosen variables: aspect_ratio = 15, taper = 0.5, t_c = 0.15. 14 model turns, 30 tool calls, 391,406 input and 53,468 output tokens. Agent run `A9aa72ae16ffd`, profile `bead9654b7e7`.

**Agent's reasoning.** Objective is min MTOM. The kernel's mass chain is: W/S is pinned by the stall/landing limit (73.08 kg/m2, both checks exactly binding), so wing area only follows MTOM; S/C is driven by climb; and the pack is sized by the take-off C-rate limit, not by energy. MTOM therefore falls almost only through L/D_max, which raises e and cuts both cruise energy and climb power.

Two levers moved the number, and both are reviewed ledger choices, not changes to the brief:
1. Aspect ratio. With raymer_calibrated the wing mass does respond to geometry, so MTOM vs AR is a real U-curve: 572.9 kg at AR 8.33 (S2 start), a minimum near AR 14, and 504.9 kg at AR 20. I ran the optimiser on AR alone (interior optimum, no bound hit) and got 491.3 kg at AR 13.99.
2. Battery pack pair. c_rate_max v2 (2.051) and pack_wh_kg v2 (190) are inconsistent: the pack is C-rate-sized, so the lower C-rate inflates the same pack mass. Version 1 of each is a self-consistent reviewed pair (2.627 1/h with 177 Wh/kg) and is the conservative direction on specific energy. With that pair the MTOM drops from 557 to ~492 kg, and -0.948 elasticity on c_rate_max shows why. I kept cd0_override v1 = 0.042 (the conservative Risen-calibrated build-up gives 0.0337 and ~16 kg less, which is why I ran it only as a sensitivity, state S924d7849ae57a01e, and did not baseline it).

Final hold: I set AR 14 to 15.0 (+1.5 kg, +0.3% MTOM) deliberately. At AR 13.99 the energy-driven and C-rate-driven pack masses are coincident to 4 decimals, so any error in either model inverts the sizing and can go infeasible; at AR 15 the energy need (117.8 kg) sits 2.5% under the C-rate need (120.8 kg), range is 75.2 km against the 71.6 km requirement instead of 71.6 exactly, and the take-off ground roll has 28 m more margin. The optimiser's answer at the knife-edge is the better number, this is the better aircraft. t_c and taper are held at the inherited 0.15 / 0.5 - the optimiser pushes both to bounds for structural mass credit, but t_c = 0.20 / taper = 0.30 has no credib le drag or tip-stall penalty in this kernel. Installed power and wing loading are left to the constraint solver (geometry_mode = constraint); both were verified as real drivers by sweeping installed_power downward.

**Risks it raised.**
- Three checks sit exactly on their limit with zero margin: stall V_S0 (48.365 kt), landing distance over 15 m (475.2 m) and take-off C-rate (2.627 1/h). The first two are structural - the kernel sizes W/S from the landing/stall limit, so a designer wanting stall margin must accept a larger MTOM. The third is inherent to a C-rate-sized pack.
- The whole 65-kg gain rests on switching c_rate_max and pack_wh_kg from version 2 to version 1. Both are reviewed, but they must be adopted as a pair: v1 Wh/kg with v2 C-rate is worse than v2/v2, and the pack specific power at take-off is already 465 W/kg against a 600 W/kg ceiling. A cell-level review of the maximum discharge C-rate is the single most valuable research ticket here.
- Pack sized at 120.8 kg / 21.4 kWh, 47.5 L. battery_bay_l is 0 (volume not checked) and battery_install_frac is 0, so no installation structure or mounting mass is counted; a real bay can fail on volume before mass.
- SoH EOL is 0.8, so range at end of life is 46.5 km against the 71.6 km target, and V_mp endurance 0.44 h against the 1.5 h endurance requirement. No kernel check enforces range or endurance at EOL, so the design passes on BOL energy only.
- Service ceiling reads 12 000 m - the solver cap, not a real number (no power lapse with altitude). Take-off and landing distances carry the empirical 1.5 factor. CG, structural sizing and cost are not modelled; tail sizing is volume coefficients only, so no stability or trim check backs the AR 15 wing.
- C_D0 is the 0.042 override, which is dominated by fixed-gear D/q (0.0178 of 0.042). If a cleaner airframe is proposed, the Risen-calibrated build-up gives 0.0337 and about 16 kg less MTOM, so gear fairing is worth more than any aerodynamic refinement of the wing.
- Raymer-calibrated structural weights are calibrated to the Risen at one MTOM; extrapolating to a 493 kg, 10.06 m span aircraft at AR 15 (wing 55.4 kg, 12.4% of MTOM) is outside that calibration, and the mass fraction is low enough that a class-II structural check should be run before the number is used for sizing.
