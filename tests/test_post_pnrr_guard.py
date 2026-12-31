"""Focused checks of the actual UI award guard and normative register."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

ROOT=Path(__file__).resolve().parents[1]
APP=ast.parse((ROOT/"app_mensile.py").read_text(encoding="utf-8"))
def binding(tree,key):
    return next(node for node in ast.walk(tree) if isinstance(node,ast.Assign)
        and any(isinstance(t,ast.Name) and t.id==key for t in node.targets))

@pytest.mark.parametrize("declared,reference,pct,expected",[
    (False,"",40,0),(False,"OLD-FICTION",40,0),(True," ",40,0),(True,"DEMO-FICTION",40,40),
])
def test_actual_award_guard(declared, reference,pct,expected):
    env={"bp_pnrr_declared":declared,"bp_pnrr_reference":reference,"_bp_pnrr_input":pct}
    exec(compile(ast.Module(body=[binding(APP,"bp_historical_pnrr_awarded"),
        binding(APP,"bp_pnrr_pct")],type_ignores=[]),"<actual UI guard>","exec"),env)
    assert env["bp_pnrr_pct"]==expected

def test_defaults_and_law():
    calc=ast.parse((ROOT/"core"/"calculation_engine.py").read_text(encoding="utf-8"))
    for tree in (APP,calc):
        assert ast.literal_eval(binding(tree,"BP_PNRR_QUOTA_PCT_DEFAULT").value)==0.0
    data=json.loads((ROOT/"normativa_versions.json").read_text(encoding="utf-8"))
    law=next(n for n in data["norme"] if n["id"]=="legge_242_2026_art1_commi_468_471")
    assert law["applicato_in_app"] is False
    assert law["valori_chiave"]["quota_massima_contributo_pct"]==40
    assert law["valori_chiave"]["decreto_attuativo_giorni"]==60
    assert law["fonte_url"].endswith("26G00262/sg")
    historical=next(n for n in data["norme"] if n["id"]=="dm_biometano_2022")
    assert historical["valori_chiave"]["BP_PNRR_QUOTA_PCT_DEFAULT"]==0
