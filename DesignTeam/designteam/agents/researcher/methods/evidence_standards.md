# Evidence standards

- A recommendation to change a value needs at least one Tier A or B source. Tier C alone supports "keep" or "insufficient evidence" only.
- Prefer data from aircraft that have flown over projections. State the year of each figure.
- Battery figures: record whether a number is cell level or pack level, the discharge rate it was measured at, and whether it is beginning or end of life. The kernel's `pack_wh_kg` is pack level, beginning of life.
- Efficiency figures: record the operating point (cruise, climb, static).
- The repository already holds sourced data that counts as evidence: `WPPestimation/eacsize/data/electric_aircraft.json` (flown electric aircraft, with sources and confidence) and `WeightEstimation/data/fleet/fleet_clusters.csv`.
- The proposed value must lie inside the kernel's valid range for the entry; if the evidence points outside it, say so in the dossier and recommend "keep" with a note for the kernel owner.
