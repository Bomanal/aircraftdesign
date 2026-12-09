# Aerospace Data Normalization & Correlated Uncertainty Rules

## Normalization Checklist (Mandatory per Evidence Row)
Always separate and explicitly state:
1. **System level:** cell vs. module vs. installed pack (with enclosure, BMS, thermal plates, DO-311A containment); bare motor vs. installed powertrain (inverter + cooling + harness).
2. **Operating condition:** ISA sea level vs. hot-and-high; beginning-of-life (BoL) vs. end-of-life (EoL, 80% SoH); dry vs. wet runway; clean vs. bug-contaminated wing.
3. **Maturity & year:** flown type-certified (TRL 9, Tier A) vs. flight-tested demonstrator (TRL 6-7, Tier B) vs. brochure/press-release target (Tier C). Never recommend a change on Tier C alone.

## Correlated Technology Trade-Offs
- Never cherry-pick incompatible optima across sources: high-specific-energy cells (`>250 Wh/kg` cell) almost always trade off lower peak C-rate (`<=2C`) and shorter cycle life (`<1,000` cycles), whereas high-power cells (`>=3-5C`) carry lower Wh/kg.
- Whenever researching `pack_wh_kg`, report the paired `c_rate_max`, `soh_eol`, and `battery_install_frac` from the same aircraft/pack family in your dossier summary.
- Require at least **2 independent Tier A/B sources** before proposing to narrow an assumption's plausible range by more than 30%.

## Search & Verification Workflow
- When `web_search` (Tavily) is available, search specifically for FAA/EASA TCDS, POH/AFM data, NASA NTRS reports, and peer-reviewed studies.
- Always open the target URL with `web_fetch` before citing it so your verbatim quote (<= 25 words) is verified against the fetched page text.
