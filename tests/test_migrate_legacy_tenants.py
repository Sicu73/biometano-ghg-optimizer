"""Synthetic SQLite fixtures only; no application database or credentials."""
from pathlib import Path
import hashlib
import sqlite3
import uuid
import pytest
from scripts import migrate_legacy_tenants as mig

TENANT="b89b6f5c-bf48-4a2d-b2ec-d6ab44c3f56a"
OTHER="b6c574e8-8046-4d40-9036-11e5821f1f88"
MAPPING=[{"legacy_plant":"legacy-A","tenant_id":TENANT,"target_plant":"plant-A"}]
TARGET=f"t::{TENANT}::plant-A"

@pytest.fixture
def databases(tmp_path):
    daily=tmp_path/"daily-synthetic.db"; users=tmp_path/"users-synthetic.db"
    with sqlite3.connect(daily) as c:
        c.executescript("""
        CREATE TABLE daily_entries(plant_id TEXT NOT NULL,date TEXT NOT NULL,feedstock_type TEXT NOT NULL,qty_t REAL NOT NULL,notes TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(plant_id,date,feedstock_type));
        CREATE TABLE daily_hours(plant_id TEXT NOT NULL,date TEXT NOT NULL,hours_per_day REAL NOT NULL,remi_e REAL,notes TEXT,remi_e_measured INTEGER,PRIMARY KEY(plant_id,date));
        CREATE TABLE month_meta(plant_id TEXT NOT NULL,year INTEGER NOT NULL,month INTEGER NOT NULL,regime TEXT,threshold REAL,saved_at TEXT NOT NULL,PRIMARY KEY(plant_id,year,month));
        INSERT INTO daily_entries VALUES('legacy-A','2026-01-15','synthetic',1.25,'note','time');
        INSERT INTO daily_hours VALUES('legacy-A','2026-01-15',0,0,'REMI note',NULL);
        INSERT INTO month_meta VALUES('legacy-A',2026,1,'scenario',80,'time');
        INSERT INTO month_meta VALUES('t::demo-abc::other',2026,2,'demo',NULL,'time');
        """)
    with sqlite3.connect(users) as c:
        c.execute("CREATE TABLE users(tenant_id TEXT NOT NULL,is_active INTEGER NOT NULL)")
        c.executemany("INSERT INTO users VALUES(?,?)",[(TENANT,1),(OTHER,0)])
    return daily,users,tmp_path/"new-verified.db"


def test_copy_preserves_payload_and_original(databases):
    daily,users,out=databases
    before_daily=daily.read_bytes();before_users=users.read_bytes()
    plan=mig.plan(daily,users,MAPPING)
    assert plan["mapping"][0]["rows"]==dict.fromkeys(mig.TABLES,1)
    assert plan["demo_namespaces_preserved"]==1 and not out.exists()
    result=mig.execute_copy(daily,users,MAPPING,out,plan["plan_sha256"])
    assert result["output_verified"] and result["output_sha256"]==hashlib.sha256(out.read_bytes()).hexdigest()
    assert daily.read_bytes()==before_daily and users.read_bytes()==before_users
    with sqlite3.connect(out) as c:
        assert c.execute("SELECT * FROM daily_hours WHERE plant_id=?",(TARGET,)).fetchone()==(TARGET,"2026-01-15",0,0,"REMI note",None)
        assert c.execute("SELECT feedstock_type,qty_t,notes,updated_at FROM daily_entries WHERE plant_id=?",(TARGET,)).fetchone()==("synthetic",1.25,"note","time")
        assert c.execute("SELECT regime,threshold,saved_at FROM month_meta WHERE plant_id=?",(TARGET,)).fetchone()==("scenario",80,"time")
        assert c.execute("SELECT count(*) FROM month_meta WHERE plant_id='t::demo-abc::other'").fetchone()==(1,)
    with pytest.raises(ValueError,match="new path"): mig.execute_copy(daily,users,MAPPING,out,plan["plan_sha256"])


def test_target_collision(databases):
    daily,users,out=databases
    with sqlite3.connect(daily) as c: c.execute("INSERT INTO month_meta VALUES(?,2026,2,'different period',80,'time')",(TARGET,))
    with pytest.raises(ValueError,match="Target already"): mig.plan(daily,users,MAPPING)
    assert not out.exists()


def test_inactive_tenant(databases):
    daily,users,out=databases
    mapping=[{**MAPPING[0],"tenant_id":OTHER}]
    with pytest.raises(ValueError,match="not active"): mig.plan(daily,users,mapping)
    assert not out.exists()


def test_unmapped_legacy_blocks_execution(databases):
    daily,users,out=databases
    with sqlite3.connect(daily) as c: c.execute("INSERT INTO month_meta VALUES('unmapped',2026,2,'other',80,'time')")
    plan=mig.plan(daily,users,MAPPING)
    assert plan["unmapped_legacy_plants"]==1
    with pytest.raises(ValueError,match="Unmapped"): mig.execute_copy(daily,users,MAPPING,out,plan["plan_sha256"])
    assert not out.exists()


def test_input_changed_invalidates_approval(databases):
    daily,users,out=databases
    plan=mig.plan(daily,users,MAPPING)
    with sqlite3.connect(daily) as c: c.execute("UPDATE daily_entries SET qty_t=9")
    with pytest.raises(ValueError,match="hash does not match"): mig.execute_copy(daily,users,MAPPING,out,plan["plan_sha256"])
    assert not out.exists()


def test_reject_sidecar_and_noncanonical_mapping(databases):
    daily,users,out=databases
    with pytest.raises(ValueError,match="already namespaced|identifiers"): mig.plan(daily,users,[{**MAPPING[0],"legacy_plant":"t::demo::a"}])
    Path(str(daily)+"-wal").touch()
    with pytest.raises(ValueError,match="sidecar"): mig.plan(daily,users,MAPPING)


def test_invalid_period_or_missing_metadata(databases):
    daily,users,out=databases
    with sqlite3.connect(daily) as c: c.execute("UPDATE daily_entries SET date='2026-02-01'")
    with pytest.raises(ValueError,match="metadata"): mig.plan(daily,users,MAPPING)
    assert not out.exists()


def test_refuse_source_as_output_and_duplicate_mapping(databases):
    daily,users,out=databases
    plan=mig.plan(daily,users,MAPPING)
    with pytest.raises(ValueError,match="new path"):mig.execute_copy(daily,users,MAPPING,daily,plan["plan_sha256"])
    with pytest.raises(ValueError,match="Duplicate"):mig.plan(daily,users,MAPPING*2)


def test_missing_or_unexpected_schema(databases):
    daily,users,out=databases
    with sqlite3.connect(daily) as c: c.execute("CREATE TABLE unknown_scoped(plant_id TEXT)")
    with pytest.raises(ValueError,match="Unknown plant-scoped"):mig.plan(daily,users,MAPPING)
