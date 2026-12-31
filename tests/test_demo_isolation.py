"""Synthetic-only regression: explicit public demo cannot access real stores."""
from datetime import date
import hashlib
import sqlite3

import pytest
from streamlit.testing.v1 import AppTest
from core import auth, persistence, analytics, leads, download_gate

_SCRIPT = """
import streamlit as st
from datetime import date
from core import persistence as p
from core.daily_model import DailyEntry
st.session_state["effective_db"] = p.init_db()
if st.session_state.get("action") == "save":
    p.save_month(2026,1,[DailyEntry(date(2026,1,1), {"Liquame bovino": 7.0})],plant_id="P")
if st.session_state.get("action") == "delete":
    p.delete_month(2026,1,plant_id="P")
st.session_state["months"] = p.list_saved_months("P")
st.session_state["entries"] = p.load_month(2026,1,plant_id="P")
try:
    p.init_db(st.session_state["legacy_path"])
except PermissionError:
    st.session_state["explicit_path_refused"] = True
"""


def test_two_actual_demo_sessions_keep_own_memory_and_never_touch_legacy(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy-synthetic.db"
    monkeypatch.setattr(persistence, "_DEFAULT_DB_PATH", str(legacy))
    persistence.init_db(str(legacy))
    with sqlite3.connect(legacy) as conn:
        conn.execute("INSERT INTO month_meta VALUES ('P',2026,1,'legacy',80,'2026-01-01')")
    fingerprint = hashlib.sha256(legacy.read_bytes()).hexdigest()
    def session():
        at = AppTest.from_string(_SCRIPT)
        at.secrets["auth"] = {"demo_mode": True}
        at.session_state["legacy_path"] = str(legacy)
        return at
    a, b = session(), session()
    a.session_state["action"] = "save"
    a.run(); b.run()
    assert not a.exception and not b.exception
    assert a.session_state["months"] == [(2026, 1)]
    assert a.session_state["entries"][0].feedstocks == {"Liquame bovino": 7.0}
    assert b.session_state["months"] == [] and b.session_state["entries"] == []
    assert a.session_state["effective_db"] != b.session_state["effective_db"]
    assert a.session_state["effective_db"].startswith("file:metaniq-demo-")
    assert a.session_state["explicit_path_refused"] and b.session_state["explicit_path_refused"]
    a.session_state["action"] = "read"; a.run()
    assert not a.exception and a.session_state["months"] == [(2026, 1)]
    b.session_state["action"] = "save"; b.run()
    assert not b.exception and b.session_state["months"] == [(2026, 1)]
    a.session_state["action"] = "delete"; a.run()
    assert not a.exception and a.session_state["months"] == []
    b.session_state["action"] = "read"; b.run()
    assert not b.exception and b.session_state["months"] == [(2026, 1)]
    assert hashlib.sha256(legacy.read_bytes()).hexdigest() == fingerprint
    assert sorted(p.name for p in tmp_path.iterdir()) == ["legacy-synthetic.db"]


def test_demo_outside_session_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "is_demo_mode", lambda: True)
    monkeypatch.setattr(persistence, "_DEFAULT_DB_PATH", str(tmp_path / "no.db"))
    with pytest.raises(PermissionError):
        persistence.init_db()
    assert not list(tmp_path.iterdir())


def test_demo_analytics_and_lead_delivery_never_open_any_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "is_demo_mode", lambda: True)
    monkeypatch.setattr(leads, "_DEFAULT_DB_PATH", str(tmp_path / "lead.db"))
    def forbidden(*args, **kwargs):
        pytest.fail("demo attempted to access a backend")
    monkeypatch.setattr(analytics, "_secrets_section", forbidden)
    monkeypatch.setattr(analytics, "SqliteBackend", forbidden)
    monkeypatch.setattr(analytics, "SupabaseBackend", forbidden)
    monkeypatch.setattr(analytics, "AbacusBackend", forbidden)
    monkeypatch.setattr(download_gate, "_secrets", forbidden)
    monkeypatch.setattr(download_gate, "_post_webhook", forbidden)
    monkeypatch.setattr(download_gate, "_post_formsubmit", forbidden)
    monkeypatch.setattr(download_gate, "_post_supabase", forbidden)
    assert analytics.get_backend() is None
    assert analytics.record_visit(session_id="fake") is False
    assert analytics.get_stats() == analytics.VisitStats()
    results = download_gate.deliver(download_gate.Identity("Fake", "demo@example.test"), "report")
    assert results == {k: False for k in ("webhook", "email", "supabase", "sqlite", "persisted")}
    assert leads.log_lead(email="demo@example.test") is False
    with pytest.raises(PermissionError):
        leads.init_leads_table()
    assert not list(tmp_path.iterdir())


def test_demo_gate_unlock_is_session_only(monkeypatch):
    monkeypatch.setattr(auth, "is_demo_mode", lambda: True)
    state = {}
    monkeypatch.setattr(download_gate, "_session", lambda: state)
    assert download_gate.unlock("Fake Name", "fake@example.test") == (True, "")
    assert download_gate.is_unlocked()
    assert download_gate.current_identity().email == "fake@example.test"
    state.clear()
    assert download_gate.current_identity() is None
    monkeypatch.setattr(auth, "current_user", lambda: pytest.fail("demo auth database read"))
    assert not download_gate.is_unlocked()
