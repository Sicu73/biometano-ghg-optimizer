"""Public-demo logger has no external telemetry or user-data persistence."""
import logging
import sys
from types import SimpleNamespace
from core import logging_setup as logs


def test_demo_blocks_dsn_and_file_logging(monkeypatch, capsys):
    init_calls = []
    writes = []
    monkeypatch.setattr(logs, "is_demo_mode", lambda: True)
    monkeypatch.setattr(logs, "_CONFIGURED", False)
    monkeypatch.setattr(logs, "_SENTRY_INITIALIZED", False)
    monkeypatch.setattr(logs, "RotatingFileHandler", lambda *a, **k: writes.append((a,k)))
    monkeypatch.setattr(logs, "Path", lambda *a: (_ for _ in ()).throw(AssertionError("demo must not touch disk")))
    monkeypatch.setitem(sys.modules, "streamlit", SimpleNamespace(secrets={"sentry":{"dsn":"https://synthetic.invalid/1"}}))
    monkeypatch.setitem(sys.modules, "sentry_sdk", SimpleNamespace(init=lambda **kw: init_calls.append(kw)))
    logs._setup_root()
    logs._init_sentry()
    logger=logs.get_logger("app")
    logger.warning("synthetic plant ID")
    assert logger.disabled and not logger.propagate and not logger.handlers
    assert init_calls == [] and writes == []
    assert "synthetic plant ID" not in capsys.readouterr().err
    assert logs._CONFIGURED is False and logs._SENTRY_INITIALIZED is False


def test_nondemo_keeps_configured_sentry(monkeypatch):
    init_calls = []
    monkeypatch.setattr(logs, "is_demo_mode", lambda: False)
    monkeypatch.setattr(logs, "_SENTRY_INITIALIZED", False)
    monkeypatch.setitem(sys.modules, "streamlit", SimpleNamespace(secrets={"sentry":{"dsn":"https://synthetic.invalid/1","traces_sample_rate":0.2}}))
    monkeypatch.setitem(sys.modules, "sentry_sdk", SimpleNamespace(init=lambda **kw: init_calls.append(kw)))
    monkeypatch.setattr(logs, "_read_version",lambda: "synthetic")
    logs._init_sentry()
    assert len(init_calls)==1
    assert init_calls[0]["dsn"]=="https://synthetic.invalid/1"
    assert init_calls[0]["send_default_pii"] is False
    assert logs._SENTRY_INITIALIZED is True
