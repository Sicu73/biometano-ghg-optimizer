from datetime import date
import sqlite3
import pytest
from core.daily_model import DailyEntry, DailyComputed, compute_daily
from core.monthly_aggregate import aggregate_month
from core.validators import validate_daily_entry
from core.persistence import save_month, load_month, init_db

D=date(2026,1,1)

@pytest.fixture(autouse=True)
def _synthetic_db_mode(monkeypatch):
    import core.auth as auth
    from types import SimpleNamespace
    monkeypatch.setattr(auth, "is_demo_mode", lambda: False)
    monkeypatch.setattr(auth, "current_user", lambda: SimpleNamespace(tenant_id="test", is_active=True))


def test_daily_zero_hours_and_entry_default():
    assert compute_daily(DailyEntry(D,hours_per_day=0)).hours_per_day == 0
    assert compute_daily(DailyEntry(D,hours_per_day=8)).hours_per_day == 8
    assert compute_daily(DailyEntry(D),{"hours_per_day":0}).hours_per_day == 0
    assert compute_daily(DailyEntry(D,remi_vb=1,hours_per_day=0),{"plant_net_smch":300}).cap_ok is None

def test_missing_date_and_nonfinite_qty():
    assert not validate_daily_entry(None, {})[0]
    for v in (float("inf"),float("nan"),True):
        assert not validate_daily_entry(D,{"feed":v})[0]

def test_partial_migration_and_stop_notes(tmp_path):
    db=str(tmp_path/"partial.db")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE daily_hours (plant_id TEXT NOT NULL, date TEXT NOT NULL, hours_per_day REAL NOT NULL, remi_vb REAL DEFAULT 0.0, PRIMARY KEY (plant_id,date))")
    init_db(db)
    with sqlite3.connect(db) as c:
        cols={row[1] for row in c.execute("PRAGMA table_info(daily_hours)")}
    assert {"remi_vb","remi_e","remi_qb_max","remi_pci","remi_rho","notes","remi_e_measured"} <= cols
    save_month(2026,1,[DailyEntry(D,notes="fermata",hours_per_day=0,remi_e_measured=True)],path=db,tenant_id="test")
    loaded=load_month(2026,1,path=db,tenant_id="test")
    assert len(loaded)==1 and loaded[0].hours_per_day==0 and loaded[0].notes=="fermata"
    assert loaded[0].remi_e_measured is True

def test_invalid_month_write_is_atomic(tmp_path):
    db=str(tmp_path/"atomic.db")
    save_month(2026,1,[DailyEntry(D,{"feed":1})],path=db,tenant_id="test")
    for entries in [[DailyEntry(date(2026,2,1),{"feed":2})],[DailyEntry(D,{"feed":2}),DailyEntry(D,{"feed":3})],[DailyEntry(D,{"feed":float("nan")})]]:
        with pytest.raises(ValueError):
            save_month(2026,1,entries,path=db,tenant_id="test")
        assert load_month(2026,1,path=db,tenant_id="test")[0].feedstocks=={"feed":1}
    assert load_month(2026,2,path=db,tenant_id="test")==[]

def test_remi_mixed_measured_estimated_and_only():
    days=[compute_daily(DailyEntry(D,remi_vb=100,remi_e=900)),
          compute_daily(DailyEntry(date(2026,1,2),remi_vb=100,remi_pci=10)),
          compute_daily(DailyEntry(date(2026,1,3),remi_vb=100,remi_e=0,remi_e_measured=True))]
    m=aggregate_month(days,year=2026,month=1)
    assert m.sm3_netti==300 and m.mwh==pytest.approx(1.9)
    assert m.n_days_with_data==3
    assert m.remi_e_measured_total==900 and m.remi_e_estimated_days==1 and m.remi_e_estimated
    assert "Non verificabile" in m.validity_label()

def test_missing_ghg_cap_or_threshold_not_verifiable():
    from core.monthly_aggregate import MonthlyAggregate
    m=MonthlyAggregate(n_days_with_data=1,saving_pct=95,ghg_threshold_pct=80,cap_authorized_smch=300,total_hours=24,sm3_netti=1000)
    assert "Non verificabile" in m.validity_label()
    m.ghg_evidence_available=True
    assert "Non verificabile" in m.validity_label()
    m.cap_evidence_available=True
    m.cap_authorized_smch=0
    assert "Non verificabile" in m.validity_label()
    m.cap_authorized_smch=300
    m.ghg_threshold_pct=0
    assert "Non verificabile" in m.validity_label()
    assert m.saving_pct_net_is_independent is False


def test_persistence_requires_auth_and_rejects_another_tenant(tmp_path, monkeypatch):
    import core.auth as auth
    from types import SimpleNamespace
    monkeypatch.setattr(auth,"is_demo_mode",lambda: False)
    monkeypatch.setattr(auth,"current_user",lambda: None)
    db=str(tmp_path/"auth.db")
    with pytest.raises(PermissionError):
        save_month(2026,1,[DailyEntry(D,{"feed":1})],path=db)
    monkeypatch.setattr(auth,"current_user",lambda: SimpleNamespace(tenant_id="A",is_active=True))
    with pytest.raises(PermissionError):
        save_month(2026,1,[DailyEntry(D,{"feed":1})],path=db,tenant_id="B")
    save_month(2026,1,[DailyEntry(D,{"feed":1})],path=db)
    monkeypatch.setattr(auth,"current_user",lambda: SimpleNamespace(tenant_id="B",is_active=True))
    assert load_month(2026,1,path=db)==[]


def test_legacy_rows_are_not_visible(tmp_path,monkeypatch):
    import core.auth as auth
    from types import SimpleNamespace
    monkeypatch.setattr(auth,"is_demo_mode",lambda: False)
    monkeypatch.setattr(auth,"current_user",lambda: SimpleNamespace(tenant_id="A",is_active=True))
    db=str(tmp_path/"legacy.db")
    init_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO daily_entries(plant_id,date,feedstock_type,qty_t,notes,updated_at) VALUES(?,?,?,?,?,?)",("default",D.isoformat(),"feed",1.0,"","test"))
    assert load_month(2026,1,path=db)==[]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_entries").fetchone()[0]==1
