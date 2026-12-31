"""Synthetic config cases only, never inspect actual deployment secrets."""
import sys
from types import SimpleNamespace

import pytest
from core import auth


@pytest.fixture
def fake(tmp_path, monkeypatch):
    p = tmp_path / "public_demo_profile.json"
    monkeypatch.setattr(auth, "_PUBLIC_DEMO_PROFILE", p)
    st = SimpleNamespace(secrets={})
    monkeypatch.setitem(sys.modules, "streamlit", st)
    return p, st


def test_absent_profile_fails_closed(fake):
    p, st = fake
    assert not auth.is_demo_mode()
    st.secrets = {"auth": {"demo_mode": True}}
    assert auth.is_demo_mode()


def test_explicit_repository_profile_and_private_override(fake):
    p, st = fake
    p.write_text('{"public_demo":true}', encoding="utf-8")
    assert auth.is_demo_mode()
    st.secrets = {"auth": {"unrelated_config": "synthetic"}}
    assert auth.is_demo_mode()
    st.secrets = {"auth": {"demo_mode": False}}
    assert not auth.is_demo_mode()
    st.secrets = {"auth": {"demo_mode": True}}
    assert auth.is_demo_mode()


@pytest.mark.parametrize("body", ['no-json', '{}', '{"public_demo":false}', '{"public_demo":1}', '{"public_demo":"true"}', '{"public_demo":true,"public_demo":false}', '{"public_demo":false,"public_demo":true}', '{"public_demo":true,"other":true}', '[["public_demo",true]]', 'true'])
def test_bad_profile_fails_closed(fake, body):
    p, st = fake
    p.write_text(body, encoding="utf-8")
    assert not auth.is_demo_mode()


@pytest.mark.parametrize("bad", [None, "true", 1, [], True, 0])
def test_bad_auth_never_falls_back_to_profile(fake, bad):
    p, st = fake
    p.write_text('{"public_demo":true}', encoding="utf-8")
    st.secrets = {"auth": bad}
    assert not auth.is_demo_mode()


@pytest.mark.parametrize("bad", [None, "true", 1, [], 0, {}])
def test_bad_explicit_setting_never_falls_back(fake, bad):
    p, st = fake
    p.write_text('{"public_demo":true}', encoding="utf-8")
    st.secrets = {"auth": {"demo_mode": bad}}
    assert not auth.is_demo_mode()


def test_secrets_error_fails_closed(fake):
    p, st = fake
    p.write_text('{"public_demo":true}', encoding="utf-8")
    class Broken:
        def get(self, *args):
            raise RuntimeError("synthetic error")
    st.secrets = Broken()
    assert not auth.is_demo_mode()


def test_actual_streamlit_auth_section_mapping_and_explicit_private_override():
    from streamlit.testing.v1 import AppTest
    script = """
import streamlit as st
from core.auth import is_demo_mode
st.session_state["demo"] = is_demo_mode()
"""
    public = AppTest.from_string(script)
    public.secrets["unrelated"] = {"synthetic": True}
    public.run()
    assert not public.exception and public.session_state["demo"] is True
    private = AppTest.from_string(script)
    private.secrets["auth"] = {"demo_mode": False}
    private.run()
    assert not private.exception and private.session_state["demo"] is False
