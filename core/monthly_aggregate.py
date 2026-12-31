# -*- coding: utf-8 -*-
# Copyright (c) 2026 Carlo Sicurini. All Rights Reserved.
# Metan.iQ - Biometano GHG Optimizer (DM 2022 / RED III)
# Proprietary and confidential. See LICENSE for terms.
# Commercial licensing: carlo.sicurini@gmail.com
"""core/monthly_aggregate.py — Aggregazione mensile dei calcoli giornalieri.

REGOLA DI COMPLIANCE:
  - La sostenibilita' UFFICIALE e' valutata sul totale mese
    (vedi `core/sustainability.evaluate_monthly_sustainability`).
  - Anche se singoli giorni risultano "non sostenibili" (saving < soglia),
    il mese puo' chiudere sostenibile aggregando le biomasse.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from math import isfinite

from core.calculation_engine import (
    LHV_BIOMETHANE,
    NM3_TO_MWH,
    DEFAULT_AUX_FACTOR,
    ghg_summary,
    MONTHS,
)
from core.constants import PCI_BIOMETHANE_KWH_SMC
from core.daily_model import DailyComputed


@dataclass
class MonthlyAggregate:
    """Aggregato mensile dei dati giornalieri.

    Nota su LORDO vs NETTO:
      - `sm3_gross`/`mwh_gross` sono la produzione LORDA biometano
        (resa biomasse x LHV). Su questa base si calcola e_w/saving GHG.
      - `sm3_netti`/`mwh` (= MWh netti) sono LORDO/aux_factor: e' la
        quantita' immessa in rete, usata per ricavi/CIC.
      - `saving_pct` e' calcolato dal motore `ghg_summary` come intensita'
        gCO2eq/MJ sull'energia LORDA: e' la base ufficiale di sostenibilita'
        per RED III, DM 2018, DM 2022, DM 2012/CHP, FER 2.
      - `saving_pct_net` e' un indicatore informativo (biometano): e_w
        viene riferito all'energia netta dichiarata. Non e' la base
        normativa ma serve all'utente come doppia vista.
    """
    year: int = 0
    month: int = 0
    n_days_with_data: int = 0
    biomass_total_t: float = 0.0
    feedstock_totals_t: dict[str, float] = field(default_factory=dict)
    sm3_gross: float = 0.0
    sm3_netti: float = 0.0
    mwh: float = 0.0              # MWh netti (per immissione/CIC/ricavi)
    mwh_gross: float = 0.0        # MWh lordi (base sostenibilita' GHG)
    e_total: float = 0.0          # gCO2eq/MJ ponderato sul mese (su MJ lordi)
    saving_pct: float = 0.0       # % saving mensile su LORDO (dato ufficiale)
    saving_pct_net: float = 0.0   # % saving su NETTO (informativo - biometano)
    ghg_evidence_available: bool = False
    cap_evidence_available: bool = False
    saving_pct_net_is_independent: bool = False
    sustainability_basis: str = "LORDO"  # base normativa applicata
    eec_w: float = 0.0
    e_l_w: float = 0.0           # Land Use Change ponderato (RED III)
    esca_w: float = 0.0
    etd_w: float = 0.0
    ep_w: float = 0.0
    daily_count: int = 0
    cap_ok_days: int = 0
    cap_violation_days: list[date] = field(default_factory=list)
    # Tetto autorizzativo Sm³/h netti (AUA/AIA). 0.0 = non fornito dal chiamante
    # -> il cap non blocca la validita' (comportamento storico).
    cap_authorized_smch: float = 0.0
    # Soglia GHG saving applicabile, in PERCENTUALE (80.0 = RED III
    # rete/calore). 0.0 = non fornita dal chiamante -> la validita' resta
    # sul comportamento storico (solo presenza di dati).
    ghg_threshold_pct: float = 0.0

    # REMI metrics (consolidate mese)
    remi_vb_total: float = 0.0
    remi_e_total: float = 0.0
    remi_e_measured_total: float = 0.0
    remi_e_estimated_days: int = 0
    remi_e_estimated: bool = False  # True se E è derivato da Vb × PCI (utente non l'ha letto dal contatore)
    remi_qb_max_month: float = 0.0
    remi_pci_avg: float = 0.0
    remi_rho_avg: float = 0.0
    remi_portata_media_smch: float = 0.0
    remi_potenza_media_mw: float = 0.0
    remi_energia_specifica_kwh_smc: float = 0.0
    total_hours: float = 0.0

    def validity_label(self) -> str:
        """Etichetta di validita' del mese.

        Stessa semantica del simulatore what-if (app_mensile ~6037): un mese
        e' valido se il saving GHG raggiunge la soglia RED III applicabile E
        la produzione resta entro il tetto autorizzativo. L'etichetta finisce
        nel report PDF e in `valid_months`, che il PDF presenta come
        conformita': marcarla "OK" per la sola presenza di dati produceva una
        dichiarazione falsa (es. saving 62,7% riportato come mese conforme).

        Senza soglia nota (`ghg_threshold_pct == 0`) resta il comportamento
        storico, per non alterare i chiamanti che non la passano.
        """
        if self.n_days_with_data <= 0:
            return "❌ Nessun dato"
        if not isfinite(self.ghg_threshold_pct) or self.ghg_threshold_pct <= 0:
            return "Non verificabile: soglia GHG assente"
        if not self.ghg_evidence_available or not isfinite(self.saving_pct):
            return "Non verificabile: evidenza saving GHG assente"
        if not isfinite(self.cap_authorized_smch) or self.cap_authorized_smch <= 0:
            return "Non verificabile: tetto autorizzativo assente"
        if not self.cap_evidence_available:
            return "Non verificabile: misure REMI/ore incomplete"
        # tolleranza 1e-6: evita falsi negativi da arrotondamenti float
        saving_ok = self.saving_pct >= self.ghg_threshold_pct - 1e-6

        # Cap autorizzativo: la verifica RED III / UNI-TS 11567 e la prassi GSE
        # sono MENSILI. Si confronta la PORTATA MEDIA del mese (Sm³/h netti)
        # col tetto, NON i singoli giorni di picco: un picco isolato non rende
        # il mese non conforme se la media resta entro il tetto (coerente con
        # evaluate_monthly_sustainability). I cap_violation_days restano come
        # dato informativo ma non bloccano il verdetto.
        portata_media = (self.sm3_netti / self.total_hours
                         if self.total_hours > 0 else 0.0)
        cap_ok = True
        if self.cap_authorized_smch > 0:
            cap_ok = portata_media <= self.cap_authorized_smch + 1e-6

        if saving_ok and cap_ok:
            return "✅ Valido"

        motivi = []
        if not saving_ok:
            motivi.append(
                f"saving {self.saving_pct:.1f}% < {self.ghg_threshold_pct:.0f}%"
            )
        if not cap_ok:
            motivi.append(
                f"portata media {portata_media:.0f} Sm³/h oltre il tetto "
                f"autorizzativo di {self.cap_authorized_smch:.0f} Sm³/h"
            )
        return "❌ Non valido: " + "; ".join(motivi)

    def to_dict(self) -> dict:
        """Converte l'aggregato in un dizionario per compatibilità UI (df_res)."""
        d = {
            "Mese": MONTHS[self.month - 1] if 1 <= self.month <= 12 else str(self.month),
            "Ore": self.total_hours,
            "Sm³ lordi": self.sm3_gross,
            "Sm³ netti": self.sm3_netti,
            "MWh netti": self.mwh,
            "e_w": self.e_total,
            "Saving %": self.saving_pct,
            "Totale biomasse (t)": self.biomass_total_t,
            "Validità": self.validity_label(),
        }

        d.update({
            "ghg_evidence_available": self.ghg_evidence_available,
            "cap_evidence_available": self.cap_evidence_available,
            "saving_pct_net_is_independent": self.saving_pct_net_is_independent,
            "remi_e_estimated": self.remi_e_estimated,
            "remi_e_measured_total": self.remi_e_measured_total,
            "remi_e_estimated_days": self.remi_e_estimated_days,
            "remi_vb": self.remi_vb_total,
            "remi_e": self.remi_e_total,
            "remi_qb_max": self.remi_qb_max_month,
            "remi_pci": self.remi_pci_avg,
            "remi_rho": self.remi_rho_avg,
            "remi_portata_media": self.remi_portata_media_smch,
            "remi_potenza_media": self.remi_potenza_media_mw,
            "remi_energia_specifica": self.remi_energia_specifica_kwh_smc,
        })
        # Aggiungi i feedstock individuali per la visualizzazione tabellare
        for name, qty in self.feedstock_totals_t.items():
            d[name] = qty
        return d


def _aggregate(daily_list: list[DailyComputed], ctx: dict | None = None,
               year: int = 0, month: int = 0) -> MonthlyAggregate:
    """Helper interno: aggrega una lista di DailyComputed."""
    ctx = ctx or {}
    aux = float(ctx.get("aux_factor") or DEFAULT_AUX_FACTOR) or DEFAULT_AUX_FACTOR
    ep = float(ctx.get("ep") or 0.0)
    fossil_cmp = ctx.get("fossil_comparator")

    if year and month:
        date(year, month, 1)
        if any((d.date.year, d.date.month) != (year, month) for d in daily_list):
            raise ValueError("Data fuori dal mese richiesto")
    if len({d.date for d in daily_list}) != len(daily_list):
        raise ValueError("Data giornaliera duplicata")
    agg = MonthlyAggregate(year=year, month=month)
    agg.daily_count = len(daily_list)
    # Soglia in frazione (0-1) nel ctx, come nel resto dell'app; qui in %
    # per il confronto diretto con saving_pct.
    agg.ghg_threshold_pct = float(ctx.get("ghg_threshold") or 0.0) * 100.0

    feed_totals: dict[str, float] = {}
    cap_violations: list[date] = []
    cap_ok_days = 0
    days_with_data = 0

    for d in daily_list:
        if d.biomass_total_t > 0 or d.remi_vb > 0 or d.remi_e > 0 or d.remi_e_measured is True:
            days_with_data += 1
        for name, q in (d.feedstock_breakdown or {}).items():
            if q is None:
                continue
            feed_totals[name] = feed_totals.get(name, 0.0) + float(q)
        if d.cap_ok:
            cap_ok_days += 1
        elif d.cap_ok is False:
            cap_violations.append(d.date)

    agg.feedstock_totals_t = feed_totals
    agg.biomass_total_t = sum(feed_totals.values())
    agg.n_days_with_data = days_with_data
    agg.cap_ok_days = cap_ok_days
    agg.cap_violation_days = cap_violations
    agg.cap_authorized_smch = float(ctx.get("plant_net_smch") or 0.0)

    # Aggregazione REMI
    tot_vb = 0.0
    tot_e = 0.0
    max_qb = 0.0
    pci_sum = 0.0
    rho_sum = 0.0
    pci_days = rho_days = 0
    cap_evidence = True
    total_hours = 0.0

    for d in daily_list:
        vb = getattr(d, "remi_vb", 0.0)
        e_val = getattr(d, "remi_e", 0.0)
        qb = getattr(d, "remi_qb_max", 0.0)
        pci = getattr(d, "remi_pci", 0.0)
        rho = getattr(d, "remi_rho", 0.0)
        h = getattr(d, "hours_per_day", 24.0)
        biomass = getattr(d, "biomass_total_t", 0.0)

        tot_vb += vb
        measured = d.remi_e_measured if d.remi_e_measured is not None else e_val > 0
        if measured:
            tot_e += e_val
            agg.remi_e_measured_total += e_val
        elif vb > 0:
            tot_e += vb * (pci if pci > 0 else PCI_BIOMETHANE_KWH_SMC)
            agg.remi_e_estimated_days += 1
        max_qb = max(max_qb, qb)
        is_remi = vb > 0 or e_val > 0
        if is_remi:
            if pci > 0:
                pci_sum += pci
                pci_days += 1
            if rho > 0:
                rho_sum += rho
                rho_days += 1
        # Ore per il cap autorizzativo: giorni con PRODUZIONE (biomassa O lettura
        # REMI), coerente con Σ Sm³ / (24h × giorni con dati) e col denominatore
        # del banner UI. Prima si contavano solo i giorni REMI -> due portate
        # medie diverse sullo stesso dato in data-entry parziale.
        if biomass > 0 or is_remi:
            total_hours += h
            if h <= 0 or vb <= 0:
                cap_evidence = False

    # Estimates are calculated per day; mixed measured/estimated totals are explicit.
    agg.remi_e_estimated = agg.remi_e_estimated_days > 0
    agg.cap_evidence_available = cap_evidence and total_hours > 0 and tot_vb > 0
    agg.sm3_netti = tot_vb
    agg.mwh = tot_e / 1000.0
    agg.remi_vb_total = tot_vb
    agg.remi_e_total = tot_e
    agg.remi_qb_max_month = max_qb
    agg.total_hours = total_hours
    if pci_days > 0:
        agg.remi_pci_avg = pci_sum / pci_days
    if rho_days > 0:
        agg.remi_rho_avg = rho_sum / rho_days

    if total_hours > 0:
        agg.remi_portata_media_smch = tot_vb / total_hours
        agg.remi_potenza_media_mw = tot_e / total_hours / 1000.0
    
    if tot_vb > 0:
        agg.remi_energia_specifica_kwh_smc = tot_e / tot_vb

    # Sostenibilita' ricalcolata sull'AGGREGATO mensile (regola compliance)
    if feed_totals and agg.biomass_total_t > 0:
        try:
            summary = ghg_summary(feed_totals, aux=aux, ep=ep,
                                  fossil_comparator=fossil_cmp)
        except Exception:
            summary = {"e_w": 0.0, "saving": 0.0, "nm3_gross": 0.0,
                       "nm3_net": 0.0, "mwh_net": 0.0}
        agg.sm3_gross = float(summary.get("nm3_gross") or 0.0)
        agg.sm3_netti = tot_vb
        agg.mwh = tot_e / 1000.0
        agg.mwh_gross = float(agg.sm3_gross * NM3_TO_MWH)
        agg.e_total = float(summary.get("e_w") or 0.0)
        # saving_pct: base normativa = LORDO (gCO2eq/MJ su MJ lordi)
        agg.saving_pct = float(summary.get("saving") or 0.0)
        # NOTA TECNICA — `saving_pct_net` e' ALIAS NUMERICO di `saving_pct`.
        # Il saving GHG e' un'intensita' (gCO2eq/MJ vs comparator): il valore
        # percentuale non cambia se si riferisce all'energia LORDA o NETTA,
        # perche' al numeratore c'e' la stessa massa di CO2 (mix biomasse) e
        # al denominatore lo stesso intensita' specifica. Cambia la "base"
        # energetica nominale (MJ lordi vs MJ netti) ma non il rapporto %.
        # Mantenuto come campo separato per compatibilita' con codice/export
        # che lo referenzia; UI puo' usare etichette diverse ma il numero e'
        # garantito identico. NON e' una metrica indipendente.
        agg.saving_pct_net = agg.saving_pct  # legacy alias, not independent
        agg.ghg_evidence_available = (
            agg.sm3_gross > 0 and isfinite(agg.sm3_gross)
            and all(k in summary and isfinite(float(summary[k])) for k in ("e_w", "saving"))
            and all(d.ghg_evidence_available for d in daily_list if d.biomass_total_t > 0)
        )
        agg.sustainability_basis = "LORDO"

    # Decomposizione media pesata su MJ (per l'audit trail)
    from core.calculation_engine import _emission_factors_of, _yield_of
    total_mj = 0.0
    eec_n = e_l_n = esca_n = etd_n = ep_n = 0.0
    for name, q in feed_totals.items():
        try:
            y = _yield_of(name)
            mj = q * y * LHV_BIOMETHANE
            ef = _emission_factors_of(name, ep_default=ep) or {}
            total_mj += mj
            eec_n += float(ef.get("eec") or 0.0) * mj
            e_l_n += float(ef.get("e_l") or 0.0) * mj
            esca_n += float(ef.get("esca") or 0.0) * mj
            etd_n += float(ef.get("etd") or 0.0) * mj
            ep_n += float(ef.get("ep") or ep) * mj
        except Exception:
            continue
    if total_mj > 0:
        agg.eec_w = eec_n / total_mj
        agg.e_l_w = e_l_n / total_mj
        agg.esca_w = esca_n / total_mj
        agg.etd_w = etd_n / total_mj
        agg.ep_w = ep_n / total_mj

    return agg


def aggregate_month(daily_list: list[DailyComputed], ctx: dict | None = None,
                    year: int = 0, month: int = 0) -> MonthlyAggregate:
    """Aggrega tutti i giorni del mese in un `MonthlyAggregate`.

    La saving% e l'e_total vengono ricalcolati sull'AGGREGATO (non sono
    medie dei valori giornalieri). Questa e' la regola ufficiale di
    compliance: la sostenibilita' e' mensile.
    """
    return _aggregate(list(daily_list or []), ctx=ctx, year=year, month=month)


def progressive_to_date(daily_list: list[DailyComputed], up_to_date: date,
                        ctx: dict | None = None,
                        year: int = 0, month: int = 0) -> MonthlyAggregate:
    """Aggregato progressivo dal 1 del mese fino a `up_to_date` (incluso).

    Utile per il supporto gestionale "fine mese": permette di vedere lo
    stato cumulato a oggi e calcolare il margine residuo verso la soglia.
    """
    sub = [d for d in (daily_list or []) if d.date <= up_to_date]
    return _aggregate(sub, ctx=ctx, year=year, month=month)


__all__ = [
    "MonthlyAggregate",
    "aggregate_month",
    "progressive_to_date",
]
