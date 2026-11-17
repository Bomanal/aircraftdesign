# Known limits of the sizing kernel (eacsize)

From the eacsize README:

- First-order fidelity: fixed parabolic drag polar, constant propeller efficiency, no state-of-charge voltage sag.
- No power lapse with altitude, so the service ceiling usually reads as the 12 km solver cap. Do not treat it as real.
- Take-off distance carries an empirical factor of 1.5.
- CG, structural sizing and cost are not modelled.
- Absolute range and endurance are good to roughly 25%; trends between configurations are more reliable. The Velis Electro cross-check overpredicts endurance by about 26%.

Found when the numeric optimiser was run on its own (Phase 1 baseline):

- Wing thickness ratio `t_c`: the optimiser runs it to the 0.20 upper bound. The kernel credits thick wings with lower structural mass but applies little or no drag or maximum-lift penalty.
- Wing taper ratio `taper`: the optimiser runs it to the 0.30 lower bound for the same reason; tip-stall behaviour is not modelled.
- Aspect ratio with the `electric_regression` weight method: that method does not respond to wing geometry, so aspect ratio runs to its upper bound of 20 with no mass penalty. Aspect ratio is only meaningfully optimised with the class-II weight methods (`raymer_calibrated`, `roskam_calibrated`).
- With `roskam_calibrated`, the optimiser found a lower MTOM at a very low aspect ratio (about 5) and near-rectangular taper; treat that as suspect too.
- Tail sizing uses volume coefficients only; there is no stability or trim check.
- The pack is often sized by the C-rate limit (`c_rate_max`), not by energy. When that happens, range has spare margin and power-related choices matter more than drag.
