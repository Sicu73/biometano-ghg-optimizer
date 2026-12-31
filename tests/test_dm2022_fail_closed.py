"""Regressioni normative DM 2022; fixture sintetiche, nessun DB."""
from types import SimpleNamespace
from core.constants import (
    DM2022_GRID_LABEL, DM2022_CNG_LABEL, DM2022_LNG_LABEL,
    DM2022_UNSPECIFIED_LABEL, DM2022_THRESHOLDS,
    normalize_dm2022_end_use, bounded_processing_emissions,
)
from core.sustainability import evaluate_monthly_sustainability

def _agg(saving):
    return SimpleNamespace(saving_pct=saving, feedstock_totals_t={"x": 1.0},
                           total_hours=24.0, remi_vb_total=1000.0,
                           sm3_netti=1000.0, n_days_with_data=1)

def test_dm2022_grid_cannot_use_70_percent():
    label = normalize_dm2022_end_use("Immissione rete/calore (esistente <10 MW, primi 15 anni)")
    assert label == DM2022_GRID_LABEL
    assert DM2022_THRESHOLDS[label] == .80
    result = evaluate_monthly_sustainability(_agg(75), regime="DM 2022 (RED III)", threshold=.70,
                                            regime_constraints={"end_use": label})
    assert result["threshold"] == 80
    assert not result["simulation_pass"]
    assert not result["compliant"]
    assert result["regulatory_status"] == "non_valutabile"

def test_numeric_success_not_certification():
    result = evaluate_monthly_sustainability(_agg(90), regime="DM 2022", threshold=.65,
                                            regime_constraints={"end_use": DM2022_CNG_LABEL})
    assert result["simulation_pass"]
    assert not result["compliant"]
    assert result["regulatory_gaps"]

def test_lng_not_modelled_and_legacy_transport_not_assumed_cng():
    assert normalize_dm2022_end_use("Trasporti (BioGNL/BioCNG)") == DM2022_UNSPECIFIED_LABEL
    result = evaluate_monthly_sustainability(_agg(90), regime="DM 2022", threshold=.65,
                                            regime_constraints={"end_use": DM2022_LNG_LABEL})
    assert not result["simulation_pass"] and not result["compliant"]

def test_offgas_reduction_cannot_cancel_other_components():
    assert bounded_processing_emissions(15, 3, -8, 0, 1) == 16

def test_missing_remi_hours_not_valid():
    agg = _agg(90)
    agg.total_hours = 0
    agg.remi_vb_total = 0
    result = evaluate_monthly_sustainability(agg, regime="DM 2022", threshold=.8,
                                            regime_constraints={"end_use": DM2022_GRID_LABEL,
                                                                "max_sm3h_authorized": 100})
    assert not result["simulation_pass"] and not result["compliant"]


def test_dm2022_comparators_and_unspecified_transport():
    from core.constants import DM2022_COMPARATORS
    assert DM2022_COMPARATORS[DM2022_GRID_LABEL] == 80
    assert DM2022_COMPARATORS[DM2022_CNG_LABEL] == 94
    result = evaluate_monthly_sustainability(_agg(100), regime="DM 2022", threshold=.65,
                                            regime_constraints={"end_use": DM2022_UNSPECIFIED_LABEL})
    assert not result["simulation_pass"] and not result["compliant"]

def test_manure_credit_default_and_headless_conservative():
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    src = Path(__file__).resolve().parents[1] / "app_mensile.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_manure_credit_allowed")
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(src), "exec"), ns)
    assert ns["_manure_credit_allowed"]() is False
    ns["st"] = SimpleNamespace(session_state={})
    assert ns["_manure_credit_allowed"]() is False
    ns["st"].session_state["manure_credit_declared"] = True
    assert ns["_manure_credit_allowed"]() is True
