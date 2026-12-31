# -*- coding: utf-8 -*-
# Copyright (c) 2026 Carlo Sicurini. All Rights Reserved.
# Metan.iQ - Biometano GHG Optimizer (DM 2022 / RED III)
# Proprietary and confidential. See LICENSE for terms.
# Commercial licensing: carlo.sicurini@gmail.com
"""core/persistence.py — Persistenza SQLite per la gestione giornaliera.

Salva e ricarica i dati operativi mese-per-mese in un database SQLite
locale. Schema:
  - daily_entries(plant_id, date, feedstock_type, qty_t, notes, updated_at)
  - daily_hours(plant_id, date, hours_per_day)
  - month_meta(plant_id, year, month, regime, threshold, saved_at)

NB: il file DB NON va committato (vedi .gitignore -> data/*.db).
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from contextlib import contextmanager
from math import isfinite
from core.validators import validate_daily_entry
from datetime import date, datetime, timezone

from core.daily_model import DailyEntry


_DEFAULT_DB_DIR = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "data")
)
_DEFAULT_DB_PATH = os.path.join(_DEFAULT_DB_DIR, "metaniq_daily.db")


def _resolve_tenant(tenant_id: str | None, path: str | None = None) -> str:
    """Fail closed: authoritative identity and isolated demo."""
    from core.auth import current_user, is_demo_mode
    if is_demo_mode() is True:
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx(suppress_warning=True) is None:
            raise PermissionError("Demo disponibile solo in una sessione isolata")
        demo_tenant = st.session_state.get("_daily_demo_tenant")
        if not demo_tenant:
            demo_tenant = "demo-" + uuid.uuid4().hex
            st.session_state["_daily_demo_tenant"] = demo_tenant
        if tenant_id is not None and tenant_id != demo_tenant:
            raise PermissionError("Tenant non autorizzato")
        return demo_tenant
    user = current_user()
    if not user or not user.is_active or not user.tenant_id:
        raise PermissionError("Autenticazione richiesta per i dati giornalieri")
    if tenant_id is not None and tenant_id != user.tenant_id:
        raise PermissionError("Tenant non autorizzato")
    if "::" in user.tenant_id:
        raise PermissionError("Identificativo tenant non valido")
    return user.tenant_id


def _ns(plant_id: str, tenant_id: str) -> str:
    """Never use the old shared, unscoped namespace."""
    if not tenant_id:
        raise PermissionError("Tenant richiesto")
    return f"t::{tenant_id}::{plant_id}"


def _ensure_dir(path: str) -> None:
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


_DEMO_URI_PREFIX = "file:metaniq-demo-"
_DEMO_DB_KEY = "_daily_demo_db"


def _resolve_db_path(path: str | None) -> str:
    """Use no production DB at all in public demo, including schema creation.

    Each Streamlit session retains its own named in-memory SQLite database.
    The keeper keeps it alive across reruns; SQLite discards it when the session
    and its last connection are released. No files or backups are created.
    """
    from core.auth import is_demo_mode
    if is_demo_mode() is True:
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx(suppress_warning=True) is None:
            raise PermissionError("Demo disponibile solo in una sessione isolata")
        if path is not None:
            raise PermissionError("Percorsi database espliciti vietati in demo")
        existing = st.session_state.get(_DEMO_DB_KEY)
        if existing is None:
            uri = f"{_DEMO_URI_PREFIX}{uuid.uuid4().hex}?mode=memory&cache=shared"
            # This keeper is not used for operations, only lifetime ownership;
            # reruns and disposal can happen on a different Streamlit thread.
            keeper = sqlite3.connect(uri, uri=True, check_same_thread=False)
            st.session_state[_DEMO_DB_KEY] = (uri, keeper)
            return uri
        uri, keeper = existing
        if (not isinstance(uri, str) or not uri.startswith(_DEMO_URI_PREFIX)
                or not isinstance(keeper, sqlite3.Connection)):
            raise PermissionError("Database demo non valido")
        return uri
    if path is not None and str(path).startswith(_DEMO_URI_PREFIX):
        raise PermissionError("Database demo non utilizzabile fuori dalla sessione")
    return path or _DEFAULT_DB_PATH


@contextmanager
def _connect(path: str):
    if str(path).startswith(_DEMO_URI_PREFIX):
        # Only the resolver can produce the current session's memory URI.
        if path != _resolve_db_path(None):
            raise PermissionError("Database demo non autorizzato")
        conn = sqlite3.connect(path, uri=True)
    else:
        _ensure_dir(path)
        conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(path: str | None = None) -> str:
    """Inizializza lo schema (idempotente). Ritorna il path effettivo.

    I record legacy senza namespace restano intatti: richiedono una migrazione
    autorizzata con mappatura proprietario/impianto prima di essere visibili.
    """
    db_path = _resolve_db_path(path)
    with _connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS daily_entries (
                plant_id        TEXT NOT NULL,
                date            TEXT NOT NULL,
                feedstock_type  TEXT NOT NULL,
                qty_t           REAL NOT NULL,
                notes           TEXT DEFAULT '',
                updated_at      TEXT NOT NULL,
                PRIMARY KEY (plant_id, date, feedstock_type)
            );
            CREATE TABLE IF NOT EXISTS daily_hours (
                plant_id        TEXT NOT NULL,
                date            TEXT NOT NULL,
                hours_per_day   REAL NOT NULL DEFAULT 24.0,
                PRIMARY KEY (plant_id, date)
            );
            CREATE TABLE IF NOT EXISTS month_meta (
                plant_id        TEXT NOT NULL,
                year            INTEGER NOT NULL,
                month           INTEGER NOT NULL,
                regime          TEXT DEFAULT '',
                threshold       REAL DEFAULT 0,
                saved_at        TEXT NOT NULL,
                PRIMARY KEY (plant_id, year, month)
            );
            CREATE INDEX IF NOT EXISTS idx_daily_plant_date
                ON daily_entries (plant_id, date);
            """
        )
        conn.commit()
        # Inspect the actual schema so a partially migrated database can recover.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(daily_hours)")}
        additions = {
            "remi_vb": "REAL DEFAULT 0.0", "remi_e": "REAL DEFAULT 0.0",
            "remi_qb_max": "REAL DEFAULT 0.0", "remi_pci": "REAL DEFAULT 0.0",
            "remi_rho": "REAL DEFAULT 0.0", "notes": "TEXT DEFAULT ''",
            "remi_e_measured": "INTEGER DEFAULT NULL",
        }
        for column, definition in additions.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE daily_hours ADD COLUMN {column} {definition}")
    return db_path


def save_month(year: int, month: int, daily_entries: list[DailyEntry],
               plant_id: str = "default", regime: str = "",
               threshold: float = 0.0, path: str | None = None,
               tenant_id: str | None = None) -> int:
    """Salva (overwrite) tutti i giorni del mese specificato.

    Cancella prima i record del mese per `plant_id` e poi reinserisce
    le nuove righe (operazione idempotente). Ritorna il numero di righe
    inserite (escludendo entry con quantita' nulle).

    Multi-tenancy: se `tenant_id` non passato, viene risolto automaticamente
    da `core.auth.current_user().tenant_id`. In demo_mode, tenant_id=None →
    legacy behavior (no namespace) per backward-compat.
    """
    date(year, month, 1)
    entries = list(daily_entries or [])
    seen = set()
    for entry in entries:
        ok, errors, _ = validate_daily_entry(entry.date, entry.feedstocks)
        if not ok:
            raise ValueError("; ".join(errors))
        if (entry.date.year, entry.date.month) != (year, month):
            raise ValueError("Data fuori dal mese richiesto")
        if entry.date in seen:
            raise ValueError("Data giornaliera duplicata")
        seen.add(entry.date)
        hours = float(entry.hours_per_day)
        if not isfinite(hours) or not 0 <= hours <= 24:
            raise ValueError("Ore fuori intervallo [0, 24]")
        for key in ("remi_vb", "remi_e", "remi_qb_max", "remi_pci", "remi_rho"):
            value = getattr(entry, key, None)
            if value is not None and (isinstance(value, bool) or not isfinite(float(value)) or float(value) < 0):
                raise ValueError(f"{key}: misura non valida")
    tenant_id = _resolve_tenant(tenant_id, path)
    plant_id = _ns(plant_id, tenant_id)
    db_path = init_db(path)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    inserted = 0
    with _connect(db_path) as conn:
        # Pulizia mese
        first = f"{year:04d}-{month:02d}-01"
        last_day = 31  # over-cover
        last = f"{year:04d}-{month:02d}-{last_day:02d}"
        conn.execute(
            "DELETE FROM daily_entries WHERE plant_id = ? "
            "AND date >= ? AND date <= ?",
            (plant_id, first, last),
        )
        conn.execute(
            "DELETE FROM daily_hours WHERE plant_id = ? "
            "AND date >= ? AND date <= ?",
            (plant_id, first, last),
        )
        for entry in entries:
            d_iso = entry.date.isoformat()
            hours = float(entry.hours_per_day)
            conn.execute(
                "INSERT OR REPLACE INTO daily_hours "
                "(plant_id, date, hours_per_day, remi_vb, remi_e, remi_qb_max, remi_pci, remi_rho, notes, remi_e_measured) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (plant_id, d_iso, hours,
                 float(getattr(entry, "remi_vb", 0.0) or 0.0),
                 float(getattr(entry, "remi_e", 0.0) or 0.0),
                 float(getattr(entry, "remi_qb_max", 0.0) or 0.0),
                 float(getattr(entry, "remi_pci", 0.0) or 0.0),
                 float(getattr(entry, "remi_rho", 0.0) or 0.0),
                 str(entry.notes or ""), entry.remi_e_measured),
            )
            for fname, qty in (entry.feedstocks or {}).items():
                if qty is None:
                    continue
                try:
                    qv = float(qty)
                except (TypeError, ValueError):
                    continue
                if qv <= 0:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO daily_entries "
                    "(plant_id, date, feedstock_type, qty_t, notes, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (plant_id, d_iso, str(fname), qv,
                     str(entry.notes or ""), now_iso),
                )
                inserted += 1
        conn.execute(
            "INSERT OR REPLACE INTO month_meta "
            "(plant_id, year, month, regime, threshold, saved_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (plant_id, int(year), int(month), str(regime or ""),
             float(threshold or 0.0), now_iso),
        )
        conn.commit()
    return inserted


def load_month(year: int, month: int, plant_id: str = "default",
               path: str | None = None,
               tenant_id: str | None = None) -> list[DailyEntry]:
    """Carica tutti i giorni del mese (anche giorni mancanti tornano vuoti).

    Multi-tenancy: vedi save_month.
    """
    tenant_id = _resolve_tenant(tenant_id, path)
    plant_id = _ns(plant_id, tenant_id)
    db_path = init_db(path)
    first = f"{year:04d}-{month:02d}-01"
    last = f"{year:04d}-{month:02d}-31"
    rows: dict[str, dict[str, float]] = {}
    notes_by_day: dict[str, str] = {}
    hours_by_day: dict[str, float] = {}
    with _connect(db_path) as conn:
        cur = conn.execute(
            "SELECT date, feedstock_type, qty_t, notes "
            "FROM daily_entries WHERE plant_id = ? "
            "AND date >= ? AND date <= ? "
            "ORDER BY date, feedstock_type",
            (plant_id, first, last),
        )
        for d_iso, fname, qty, notes in cur.fetchall():
            d_map = rows.setdefault(d_iso, {})
            d_map[str(fname)] = float(qty)
            if notes:
                notes_by_day[d_iso] = str(notes)
        cur_h = conn.execute(
            "SELECT date, hours_per_day, remi_vb, remi_e, remi_qb_max, remi_pci, remi_rho, notes, remi_e_measured FROM daily_hours WHERE plant_id = ? "
            "AND date >= ? AND date <= ?",
            (plant_id, first, last),
        )
        remi_by_day = {}
        for row in cur_h.fetchall():
            d_iso = row[0]
            hours_by_day[d_iso] = float(row[1])
            if row[7]:
                notes_by_day[d_iso] = str(row[7])
            remi_by_day[d_iso] = {
                "remi_vb": float(row[2]) if row[2] is not None else 0.0,
                "remi_e": float(row[3]) if row[3] is not None else 0.0,
                "remi_qb_max": float(row[4]) if row[4] is not None else 0.0,
                "remi_pci": float(row[5]) if row[5] is not None else 0.0,
                "remi_rho": float(row[6]) if row[6] is not None else 0.0,
                "remi_e_measured": bool(row[8]) if row[8] is not None else None,
            }

    # Giorni con SOLA lettura REMI (Vb/E > 0) ma senza biomasse: sono scritti
    # in daily_hours da save_month ma assenti da daily_entries. Vanno ricaricati
    # comunque, altrimenti i loro Sm³/MWh spariscono dopo un salva+ricarica.
    # I giorni con hours ma REMI a zero e nessuna biomassa restano esclusi
    # (giorni realmente vuoti — cfr. test_persistence_empty_days).
    extra_remi_days = {
        d for d, rm in remi_by_day.items()
        if d not in rows and (any(rm.get(k, 0.0) > 0.0 for k in ("remi_vb", "remi_e", "remi_qb_max", "remi_pci", "remi_rho"))
                                or rm.get("remi_e_measured") is True
                                or hours_by_day.get(d, 24.0) != 24.0 or bool(notes_by_day.get(d)))
    }

    entries: list[DailyEntry] = []
    for d_iso in sorted(set(rows.keys()) | extra_remi_days):
        try:
            d_obj = date.fromisoformat(d_iso)
        except ValueError:
            continue
        rm = remi_by_day.get(d_iso, {})
        entries.append(DailyEntry(
            date=d_obj,
            feedstocks=rows.get(d_iso, {}),
            notes=notes_by_day.get(d_iso, ""),
            hours_per_day=hours_by_day.get(d_iso, 24.0),
            remi_vb=rm.get("remi_vb", 0.0),
            remi_e=rm.get("remi_e", 0.0),
            remi_qb_max=rm.get("remi_qb_max", 0.0),
            remi_pci=rm.get("remi_pci", 0.0),
            remi_rho=rm.get("remi_rho", 0.0),
            remi_e_measured=rm.get("remi_e_measured"),
        ))
    return entries


def list_saved_months(plant_id: str = "default",
                      path: str | None = None,
                      tenant_id: str | None = None) -> list[tuple[int, int]]:
    """Elenca i mesi salvati per il `plant_id` (ordine cronologico).

    Multi-tenancy: vedi save_month.
    """
    tenant_id = _resolve_tenant(tenant_id, path)
    plant_id = _ns(plant_id, tenant_id)
    db_path = init_db(path)
    out: list[tuple[int, int]] = []
    with _connect(db_path) as conn:
        cur = conn.execute(
            "SELECT year, month FROM month_meta WHERE plant_id = ? "
            "ORDER BY year, month",
            (plant_id,),
        )
        out = [(int(y), int(m)) for (y, m) in cur.fetchall()]
    return out


def delete_month(year: int, month: int, plant_id: str = "default",
                 path: str | None = None,
                 tenant_id: str | None = None) -> int:
    """Elimina i dati del mese per il `plant_id`. Ritorna righe cancellate.

    Multi-tenancy: vedi save_month.
    """
    tenant_id = _resolve_tenant(tenant_id, path)
    plant_id = _ns(plant_id, tenant_id)
    db_path = init_db(path)
    first = f"{year:04d}-{month:02d}-01"
    last = f"{year:04d}-{month:02d}-31"
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM daily_entries WHERE plant_id = ? "
            "AND date >= ? AND date <= ?",
            (plant_id, first, last),
        )
        n = cur.rowcount
        conn.execute(
            "DELETE FROM daily_hours WHERE plant_id = ? "
            "AND date >= ? AND date <= ?",
            (plant_id, first, last),
        )
        conn.execute(
            "DELETE FROM month_meta WHERE plant_id = ? "
            "AND year = ? AND month = ?",
            (plant_id, int(year), int(month)),
        )
        conn.commit()
    return int(n or 0)


__all__ = [
    "init_db",
    "save_month",
    "load_month",
    "list_saved_months",
    "delete_month",
]
