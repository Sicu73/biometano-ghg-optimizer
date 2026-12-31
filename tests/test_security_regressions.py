"""Synthetic security regressions. All persistence and services are isolated."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest
from core import auth, billing, audit

@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "_db_path", lambda: tmp_path / "users-test.sqlite")
    monkeypatch.setattr(audit, "log", lambda *a, **k: None)
    session = {}
    fake_st = SimpleNamespace(session_state=session, secrets={})
    monkeypatch.setitem(sys.modules, "streamlit", fake_st)
    auth.init_db()
    with auth._conn() as c:
        for uid in ("u1", "u2"):
            c.execute("INSERT INTO users(id,email,password_hash,tenant_id,role,plan,stripe_customer_id) VALUES(?,?,?,?,?,?,?)", (uid, uid+"@example.invalid","dummy-hash","t"+uid,"admin","free","cust"+uid))
    return fake_st


def test_demo_explicit_and_secret(isolated, monkeypatch):
    monkeypatch.delenv("METANIQ_JWT_SECRET", raising=False)
    for value in (None, False, "true", 1):
        isolated.secrets = {"auth":{"demo_mode":value}}
        assert auth.is_demo_mode() is False
    isolated.secrets = {"auth":{"demo_mode": True}}
    assert auth.is_demo_mode() is True
    with pytest.raises(RuntimeError): auth._jwt_secret()


def test_current_user_revocation_and_account_scope(isolated, monkeypatch):
    isolated.session_state.update(_user=object(), _jwt="synthetic")
    monkeypatch.setattr(auth,"_decode_token",lambda token:("u1",0))
    assert auth.current_user().id == "u1"
    assert [u.id for u in auth.list_users()] == ["u1"]
    assert auth.change_password("u2","old","12345678") is False
    with pytest.raises(PermissionError): auth.delete_account("u2")
    with auth._conn() as c: c.execute("UPDATE users SET session_version=1 WHERE id='u1'")
    assert auth.current_user() is None
    assert "_jwt" not in isolated.session_state
    isolated.session_state.update(_jwt="synthetic",_user=object())
    monkeypatch.setattr(auth,"_decode_token",lambda token:None)
    assert auth.current_user() is None
    assert "_user" not in isolated.session_state


def test_subscription_and_trial(isolated):
    expired=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
    with auth._conn() as c: c.execute("UPDATE users SET plan='pro',trial_ends_at=? WHERE id='u1'",(expired,))
    user=auth._row_to_user(auth._fetch_by_id("u1"))
    assert user.plan=="free" and not billing.feature_enabled(user,"all_exports")
    with auth._conn() as c: c.execute("UPDATE users SET plan='pro',stripe_subscription_id='sub_test' WHERE id='u1'")
    user=auth._row_to_user(auth._fetch_by_id("u1"))
    assert user.stripe_subscription_id=="sub_test"
    assert billing.feature_enabled(user,"all_exports")


def test_webhook_rollback_retry_and_dedup(isolated, monkeypatch):
    event={"id":"evt1","type":"customer.subscription.updated","created":10,"data":{"object":{"id":"sub_test","customer":"custu1","status":"active","metadata":{"user_id":"u1","tenant_id":"tu1","plan":"pro"},"items":{"data":[{"price":{"id":"price_test"}}]}}}}
    def verify(payload,signature,secret):
        if signature != "synthetic": raise ValueError("bad signature")
        return event
    monkeypatch.setitem(sys.modules,"stripe",SimpleNamespace(Webhook=SimpleNamespace(construct_event=verify)))
    monkeypatch.setattr(billing,"_cfg",lambda:{"secret_key":"synthetic","webhook_secret":"synthetic","price_pro_monthly":"price_test"})
    with pytest.raises(ValueError): billing.handle_webhook(b"{}","bad")
    update=billing._update_user_plan
    def fail(*a,**k): raise RuntimeError("synthetic DB failure")
    monkeypatch.setattr(billing,"_update_user_plan",fail)
    with pytest.raises(RuntimeError): billing.handle_webhook(b"{}","synthetic")
    assert auth._fetch_by_id("u1")["plan"]=="free"
    monkeypatch.setattr(billing,"_update_user_plan",update)
    assert not billing.handle_webhook(b"{}","synthetic").get("duplicate")
    assert billing.handle_webhook(b"{}","synthetic")["duplicate"]
    assert auth._fetch_by_id("u1")["stripe_subscription_id"]=="sub_test"
    event["id"]="evt_old";event["created"]=9;event["data"]["object"]["status"]="canceled"
    billing.handle_webhook(b"{}","synthetic")
    assert auth._fetch_by_id("u1")["plan"]=="pro"
    event["id"]="evt_new";event["created"]=11
    billing.handle_webhook(b"{}","synthetic")
    assert auth._fetch_by_id("u1")["plan"]=="free"


def test_webhook_checkout_no_grant_and_unknown_price(isolated, monkeypatch):
    event={"id":"evt1","type":"checkout.session.completed","created":10,"data":{"object":{"metadata":{"user_id":"u1","plan":"pro"}}}}
    monkeypatch.setitem(sys.modules,"stripe",SimpleNamespace(Webhook=SimpleNamespace(construct_event=lambda *a:event)))
    monkeypatch.setattr(billing,"_cfg",lambda:{"secret_key":"synthetic","webhook_secret":"synthetic","price_pro_monthly":"price_test"})
    billing.handle_webhook(b"{}","synthetic")
    assert auth._fetch_by_id("u1")["plan"]=="free"
    event.update(id="evt2",type="customer.subscription.updated",data={"object":{"id":"sub_test","customer":"custu1","status":"active","metadata":{"user_id":"u1","tenant_id":"tu1","plan":"pro"},"items":{"data":[{"price":{"id":"unrecognized"}}]}}})
    with pytest.raises(ValueError): billing.handle_webhook(b"{}","synthetic")
    assert auth._fetch_by_id("u1")["plan"]=="free"
