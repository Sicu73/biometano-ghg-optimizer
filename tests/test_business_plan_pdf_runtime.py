import io
import pytest
from core.business_plan import build_business_plan
from export.business_plan_pdf import build_business_plan_pdf

@pytest.mark.parametrize("eligible,ceiling", [(0,None),(8_000_000,2_900_000)])
def test_pdf_actual_render_with_declared_grant_inputs(eligible, ceiling):
    bp=build_business_plan(plant_smch=250,tariffa_eur_mwh=245,
         capex_eur_per_smch=38_000,opex_eur_per_smch_year=5_350,
         pnrr_quota_pct=40,eligible_capex_eur=eligible,grant_ceiling_eur=ceiling,
         historical_pnrr_awarded=bool(eligible),historical_pnrr_reference="TEST-2026" if eligible else None)
    result=build_business_plan_pdf(bp,{"lang":"it"})
    assert bp.pnrr_grant == (2_900_000 if eligible else 0)
    assert result.tell()==0
    data=result.getvalue()
    assert data.startswith(b"%PDF-")
    assert len(data)>1000 and b"%%EOF" in data[-100:]
