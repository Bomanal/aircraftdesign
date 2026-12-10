# Reconstruction baseline, Ablation A: kernel and numeric optimiser, no agents

Generated 2026-11-16 by `python3 -m designteam reconstruct`, kernel commit `95cfd58`. Objective: minimum MTOM subject to the kernel's checks. Optimised variables: aspect_ratio, taper, t_c. Each cell shows the value and its error against the reference.

## Pipistrel Velis Electro (flown, type certified)

Brief, derived from the kernel's analysis of the as-built aircraft: range 110 km at 170 km/h, payload 172 kg, stall 43.7 KCAS, take-off 387 m, landing 445 m, climb 4.47 m/s, pack 177 Wh/kg.

| Run | MTOM kg | Empty excl. battery kg | Pack kWh | Wing m2 | Span m | Power kW | Pack sized by | Status |
|---|---|---|---|---|---|---|---|---|
| **Reference** | **600** | **288** | **24.8** | **9.51** | **10.71** | **57.6** | | |
| closure check (real geometry and empty mass) | 600 (+0%) | 288 (+0%) | 24.8 (+0%) | 9.51 (+0%) | 10.71 (+0%) | 57.6 (+0%) |  | infeasible |
| kernel sizing, default variables (raymer_calibrated) | 562 (-6%) | 243 (-15%) | 25.9 (+5%) | 8.91 (-6%) | 8.61 (-20%) | 60.3 (+5%) | c_rate | ok |
| kernel + optimiser (raymer_calibrated) | 561 (-6%) | 243 (-15%) | 25.8 (+4%) | 8.90 (-6%) | 8.70 (-19%) | 60.0 (+4%) | c_rate | ok |
| kernel sizing, default variables (roskam_calibrated) | 598 (-0%) | 271 (-6%) | 27.5 (+11%) | 9.49 (-0%) | 8.89 (-17%) | 63.9 (+11%) | c_rate | ok |
| kernel + optimiser (roskam_calibrated) | 553 (-8%) | 216 (-25%) | 29.3 (+18%) | 8.77 (-8%) | 6.82 (-36%) | 65.1 (+13%) | c_rate | ok |
| kernel sizing, default variables (electric_regression) | 580 (-3%) | 257 (-11%) | 26.7 (+8%) | 9.19 (-3%) | 8.75 (-18%) | 62.1 (+8%) | c_rate | ok |
| kernel + optimiser (electric_regression) | 522 (-13%) | 224 (-22%) | 22.2 (-10%) | 8.27 (-13%) | 12.86 (+20%) | 51.6 (-10%) | c_rate | ok |

- kernel + optimiser (raymer_calibrated): optimum aspect_ratio = 8.51, taper = 0.3, t_c = 0.2; on a bound: taper, t_c
- kernel + optimiser (roskam_calibrated): optimum aspect_ratio = 5.3, taper = 0.944, t_c = 0.2; on a bound: t_c
- kernel + optimiser (electric_regression): optimum aspect_ratio = 20, taper = 0.3, t_c = 0.106; on a bound: aspect_ratio, taper
- closure check (real geometry and empty mass): failed check: MTOM within EU-UL600 (600.009 against 600)

Sources: WPPestimation/eacsize/presets.py (velis_electro_check); WPPestimation/eacsize/data/electric_aircraft.json (EASA TCDS A.573, Pipistrel); WeightEstimation/data/fleet/fleet_clusters.csv (pip_velis_electro: wing area, span)

## E-Hansa conversion, 950 kg (design study, not flown)

Brief, derived from the kernel's analysis of the as-built aircraft: range 72 km at 130 km/h, payload 150 kg, stall 48.4 KCAS, take-off 479 m, landing 475 m, climb 4.04 m/s, pack 190 Wh/kg.

| Run | MTOM kg | Empty excl. battery kg | Pack kWh | Wing m2 | Span m | Power kW | Pack sized by | Status |
|---|---|---|---|---|---|---|---|---|
| **Reference** | **950** | **510** | **55.1** | **13.00** | **10.51** | **100.0** | | |
| closure check (real geometry and empty mass) | 950 (+0%) | 510 (+0%) | 55.1 (+0%) | 13.00 (+0%) | 10.51 (+0%) | 100.0 (+0%) |  | ok |
| kernel sizing, default variables (raymer_calibrated) | 573 (-40%) | 234 (-54%) | 35.8 (-35%) | 7.84 (-40%) | 8.08 (-23%) | 65.0 (-35%) | c_rate | ok |
| kernel + optimiser (raymer_calibrated) | 553 (-42%) | 239 (-53%) | 31.3 (-43%) | 7.57 (-42%) | 10.13 (-4%) | 56.7 (-43%) | c_rate | ok |
| kernel sizing, default variables (roskam_calibrated) | 642 (-32%) | 281 (-45%) | 40.1 (-27%) | 8.78 (-32%) | 8.55 (-19%) | 72.8 (-27%) | c_rate | ok |
| kernel + optimiser (roskam_calibrated) | 615 (-35%) | 253 (-50%) | 40.2 (-27%) | 8.41 (-35%) | 7.70 (-27%) | 72.9 (-27%) | c_rate | ok |
| kernel sizing, default variables (electric_regression) | 782 (-18%) | 375 (-27%) | 48.9 (-11%) | 10.70 (-18%) | 9.44 (-10%) | 88.7 (-11%) | c_rate | ok |
| kernel + optimiser (electric_regression) | 539 (-43%) | 236 (-54%) | 28.9 (-47%) | 7.37 (-43%) | 12.14 (+16%) | 52.5 (-47%) | c_rate | ok |

- kernel + optimiser (raymer_calibrated): optimum aspect_ratio = 13.6, taper = 0.3, t_c = 0.2; on a bound: taper, t_c
- kernel + optimiser (roskam_calibrated): optimum aspect_ratio = 7.04, taper = 0.588, t_c = 0.147
- kernel + optimiser (electric_regression): optimum aspect_ratio = 20, taper = 0.3, t_c = 0.08; on a bound: aspect_ratio, taper, t_c

Sources: WPPestimation/eacsize/presets.py (hansa_ng_e950, from the E-Hansa study)
