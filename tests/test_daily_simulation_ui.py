"""Focused executable regression of UI statements, no auth, DB, or network."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pytest

TREE = ast.parse((Path(__file__).resolve().parents[1] / "app_mensile.py").read_text(encoding="utf-8"))

def _binding(name):
    return next(node for node in ast.walk(TREE)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets))

def _block(match):
    return next(node for node in ast.walk(TREE) if isinstance(node, ast.If) and match(ast.unparse(node)))

@pytest.mark.parametrize("biomass,ghg,cap,cap_data,path,passing,expected",[
    (0,False,250,False,"grid",False,"NON VALUTABILE"),
    (10,True,250,False,"grid",False,"NON VALUTABILE"),
    (10,True,250,True,"lng",False,"NON VALUTABILE"),
    (10,True,250,True,"grid",True,"Soglia raggiunta"),
    (10,True,250,True,"grid",False,"Soglia non raggiunta"),
])
def test_daily_compact_total_simulation(biomass,ghg,cap,cap_data,path,passing,expected):
    env={
        "_agg":SimpleNamespace(biomass_total_t=biomass,ghg_evidence_available=ghg,cap_evidence_available=cap_data),
        "_cap_smch":cap,
        "_CONST":SimpleNamespace(normalize_dm2022_end_use=lambda x:x,DM2022_LNG_LABEL="lng",DM2022_UNSPECIFIED_LABEL="unspecified"),
        "st":SimpleNamespace(session_state={"end_use_sel":path}),
        "_kpis":{"compliant":passing},
        "_t":lambda x:x,
    }
    nodes=[_binding(n) for n in ("_mtd_numeric_available","_mtd_assessment_available","_is_sust_mtd","_sust_icon_full")]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"<daily UI>","exec"),env)
    assert env["_sust_icon_full"] == expected

def test_actual_banner_heading_never_official_and_empty_neutral():
    banner=_block(lambda s: s.startswith("if not _mtd_assessment_available:") and "Esito simulazione (non certificazione)" in s)
    assert "Esito ufficiale" not in ast.unparse(banner)
    captured=[]
    env={"_mtd_assessment_available":False,"_mtd_numeric_available":False,
         "_regime_lbl":"DM 2022 (RED III)", "_t":lambda x:x,
         "st":SimpleNamespace(markdown=lambda html,**kwargs:captured.append(html))}
    exec(compile(ast.Module(body=[banner],type_ignores=[]),"<daily banner>","exec"),env)
    assert "IN ATTESA DI DATI" in captured[0]
    assert "Esito simulazione (non certificazione)" in captured[0]
    assert "NON RAGGIUNTA" not in captured[0]

def test_demo_banner_explicit_only():
    node=_block(lambda s: s.startswith("if _is_demo_mode_ui():") and "solo dati fittizi" in s)
    out=[]
    env={"st":SimpleNamespace(warning=out.append),"_t":lambda x:x,"_is_demo_mode_ui":lambda:False}
    code=compile(ast.Module(body=[node],type_ignores=[]),"<demo banner>","exec")
    exec(code,env)
    assert not out
    env["_is_demo_mode_ui"]=lambda:True
    exec(code,env)
    assert len(out)==1 and "nessuna certificazione" in out[0] and "Non inserire dati reali" in out[0]


def test_demo_cta_never_renders_identity_form():
    cta=_block(lambda s: s.startswith("if not _is_demo_mode_ui():") and "lead_demo_form" in s)
    assert cta
    # In demo, no st object or leads API at all: executing the guarded
    # block must not even attempt to render or process the form.
    exec(compile(ast.Module(body=[cta],type_ignores=[]),"<CTA>","exec"),
         {"_is_demo_mode_ui":lambda:True})


def test_demo_download_form_requests_only_fictional_data():
    source=(Path(__file__).resolve().parents[1] / "core" / "download_gate_ui.py").read_text(encoding="utf-8")
    tree=ast.parse(source)
    guard=next(n for n in ast.walk(tree) if isinstance(n,ast.If) and ast.unparse(n.test)=="is_demo_mode()")
    output=[]
    exec(compile(ast.Module(body=[guard],type_ignores=[]),"<download caption>","exec"),
        {"is_demo_mode":lambda:True,"st":SimpleNamespace(caption=output.append),"_t":lambda x:x})
    assert len(output)==1 and "esclusivamente dati fittizi" in output[0] and "Non inserire recapiti reali" in output[0]
