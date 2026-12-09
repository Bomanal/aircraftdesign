"""
Operating cost model for battery-electric light aircraft (stdlib-only port of risen_eas.py).

Computes direct operating cost (DOC) in USD and INR from an eacsize result dict:
  - Fixed annual costs: airframe + e-powertrain depreciation, cost of capital, insurance, hangar,
    annual inspection, DC charger / modular pack handling kit.
  - Variable costs: wall electricity (accounting for charger + cell charge efficiency), battery
    replacement amortised over min(cycle_life / annual_EFC, calendar_life), and motor/prop/airframe
    maintenance.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class CostParams:
    eur_usd: float = 1.08
    usd_inr: float = 85.0
    landed: float = 1.20
    airframe_ex_engine_eur: float = 229_500.0
    airframe_mass_exp: float = 0.75
    ept_eur_ref: float = 40_000.0            # at 75 kW shaft power
    four_seat_factor: float = 1.05
    pack_usd_kwh: float = 450.0              # aviation-certified pack price, USD/kWh
    cycle_life: float = 1200.0               # full equivalent cycles to 80% SoH
    calendar_life_yr: float = 8.0
    tariff_usd_kwh: float = 0.16             # commercial airfield electricity, USD/kWh
    eta_charge_cell: float = 0.96
    eta_charger: float = 0.92
    residual: float = 0.30
    coc: float = 0.08
    insurance: float = 0.025
    hangar_usd_yr: float = 4_800.0
    annual_insp_usd_yr: float = 2_800.0
    charger_usd_ref: float = 25_000.0        # fitted when annual_hours >= 600
    charger_life_yr: float = 8.0
    handling_kit_usd: float = 6_000.0        # quick-swap trolley + HV quick-disconnect
    mx_motor_usd_h_ref: float = 4.5          # at 600 kg MTOM
    mx_prop_usd_h_ref: float = 3.5
    mx_airframe_usd_h_ref: float = 10.0


def estimate_cost(results: dict, inputs: dict, assumptions: dict, annual_hours: float = 600.0,
                  sortie_h: float = 1.0, modular_packs: int = 1, load_factor: float = 0.75,
                  params: CostParams | None = None) -> dict:
    """Estimate hourly, per-km and per-seat-km DOC from an eacsize evaluation result."""
    c = params or CostParams()
    s_sum = results["summary"]
    m_res = results["mission"]
    p_res = results["performance"]
    mtom = float(s_sum["mtom_kg"])
    seats = int(inputs.get("seats", 2))
    p_kw = float(s_sum["installed_power_kw"])
    pack_kwh = max(float(s_sum["battery_kwh"]), 1e-6)
    dod = float(assumptions.get("dod", 0.90))

    scale_m = mtom / 600.0
    scale_p = p_kw / 75.0
    hf = 1.0 + 0.6 * (scale_m - 1.0)

    # Capex (USD)
    air_usd = (c.airframe_ex_engine_eur * (scale_m ** c.airframe_mass_exp) + c.ept_eur_ref * scale_p) \
        * c.eur_usd * c.landed
    if seats >= 4:
        air_usd *= c.four_seat_factor
    pack_usd = pack_kwh * c.pack_usd_kwh

    # Fixed annual costs (USD/yr)
    life_yr = 10.0 if annual_hours >= 1000.0 else 15.0
    dep = air_usd * (1.0 - c.residual) / life_yr
    coc = (air_usd * (1.0 + c.residual) / 2.0 + pack_usd / 2.0) * c.coc
    ins = c.insurance * (air_usd + pack_usd)
    hang = (c.hangar_usd_yr + c.annual_insp_usd_yr) * hf
    infra_capex = (c.charger_usd_ref * scale_m if annual_hours >= 600.0 else 0.0) \
        + (c.handling_kit_usd if modular_packs > 1 else 0.0)
    infra = infra_capex / c.charger_life_yr + (infra_capex / 2.0) * c.coc
    fixed_yr = dep + coc + ins + hang + infra

    # Mission energy throughput
    sortie_h = max(float(sortie_h), 0.25)
    t_cl_ds_h = (float(m_res.get("climb_time_min", 0.0)) / 60.0) + \
        (float(m_res.get("descent_dist_km", 0.0)) / max(float(p_res.get("v_md_kmh", 150.0)), 50.0))
    t_cr_h = max(sortie_h - t_cl_ds_h, 0.0)
    p_batt_kw = float(p_res.get("p_batt_cruise_kw", 20.0))
    e_ovh_kwh = float(m_res.get("e_overhead_kwh", 2.0))
    e_sortie_kwh = e_ovh_kwh + p_batt_kw * t_cr_h
    n_sorties = annual_hours / sortie_h
    e_annual_kwh = n_sorties * e_sortie_kwh

    # Block speed / annual km
    t_cruise_total = float(m_res.get("time_cruise_h", 0.0))
    r_cruise_total = float(m_res.get("range_cruise_km", 0.0))
    v_block_kmh = (r_cruise_total / t_cruise_total) if t_cruise_total > 0 else 160.0
    km_yr = annual_hours * v_block_kmh
    occ_avg = max(1.0, seats * load_factor)

    # Battery replacement amortisation
    efc_yr = e_annual_kwh / max(pack_kwh * dod, 1e-6)
    pack_life_yr = min(c.cycle_life / efc_yr, c.calendar_life_yr) if efc_yr > 0 else c.calendar_life_yr
    batt_yr = pack_usd / pack_life_yr

    # Electricity + maintenance
    elec_yr = (e_annual_kwh / (c.eta_charge_cell * c.eta_charger)) * c.tariff_usd_kwh
    mx_yr = (c.mx_motor_usd_h_ref * scale_m + c.mx_prop_usd_h_ref * (scale_m ** 0.4)
             + c.mx_airframe_usd_h_ref * hf) * annual_hours
    total_yr = fixed_yr + batt_yr + elec_yr + mx_yr

    # Charging turnaround estimate (1C continuous charge rate + 10 min thermal buffer)
    charge_min_1c = (e_sortie_kwh / max(pack_kwh, 1e-6)) * 60.0 + 10.0
    turnaround_min = 8.0 if modular_packs > 1 else charge_min_1c

    return dict(
        annual_hours=annual_hours,
        sortie_h=sortie_h,
        capex_airframe_usd=round(air_usd, 0),
        capex_pack_usd=round(pack_usd, 0),
        doc_usd_per_h=round(total_yr / annual_hours, 2),
        doc_inr_per_h=round((total_yr / annual_hours) * c.usd_inr, 0),
        doc_usd_per_km=round(total_yr / max(km_yr, 1.0), 3),
        doc_usd_per_seat_km=round(total_yr / max(km_yr * occ_avg, 1.0), 3),
        breakdown_usd_per_h=dict(
            fixed=round(fixed_yr / annual_hours, 2),
            battery_wear=round(batt_yr / annual_hours, 2),
            electricity=round(elec_yr / annual_hours, 2),
            maintenance=round(mx_yr / annual_hours, 2),
        ),
        battery_share_of_doc_pct=round(100.0 * batt_yr / max(total_yr, 1e-6), 1),
        pack_life_yr=round(pack_life_yr, 2),
        annual_efc=round(efc_yr, 1),
        energy_per_sortie_kwh=round(e_sortie_kwh, 2),
        v_block_kmh=round(v_block_kmh, 1),
        turnaround_min=round(turnaround_min, 1),
        assumptions=asdict(c),
    )
