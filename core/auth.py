# -*- coding: utf-8 -*-
# Copyright (c) 2026 Carlo Sicurini. All Rights Reserved.
# Metan.iQ - Biometano GHG Optimizer (DM 2022 / RED III)
# Proprietary and confidential. See LICENSE for terms.
# Commercial licensing: carlo.sicurini@gmail.com
"""core/auth.py — Sistema utenti SQLite-based (Fase 2.1 IMPLEMENTATA).

Implementazione pragmatica con SQLite locale + bcrypt + JWT. Pronta per
migrazione a PostgreSQL multi-tenant solo cambiando la connection string
(`_db_url()` legge da st.secrets["database"]["url"] o fallback SQLite locale).

API pubblica:
  signup(email, password, full_name, company) -> User
  login(email, password) -> str (JWT)
  logout()
  current_user() -> User | None
  is_demo_mode() -> bool
  init_db()

Sicurezza:
- Password hashing bcrypt (cost factor 12)
- JWT firmato HS256 con secret da st.secrets["auth"]["jwt_secret"]
- Cookie httpOnly via st.session_state (Streamlit non espone cookie HTTP
  raw, ma session_state è server-side e isolato per sessione browser)
- Email lowercase normalizzata, validation basic
"""
from __future__ import annotations

import os
import json
from collections.abc import Mapping
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


# ============================================================================
# CONFIG
# ============================================================================
_JWT_ALGO = "HS256"
_JWT_TTL_DAYS = 30
_BCRYPT_ROUNDS = 12
_TRIAL_DAYS = 14
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


# ============================================================================
# DATA CLASSES
# ============================================================================
@dataclass
class User:
    id: str
    email: str
    full_name: str | None
    company: str | None
    tenant_id: str
    role: str = "editor"        # admin | editor | viewer
    plan: str = "free"          # free | pro | enterprise
    trial_ends_at: str | None = None
    stripe_customer_id: str | None = None
    is_active: bool = True
    email_verified: bool = False
    created_at: str | None = None
    stripe_subscription_id: str | None = None


# ============================================================================
# DB BOOTSTRAP
# ============================================================================
def _db_path() -> Path:
    """Path SQLite locale fallback (data/users.db)."""
    base = Path(__file__).resolve().parent.parent / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base / "users.db"


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """Crea schema users idempotente."""
    with _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT,
                company TEXT,
                tenant_id TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'editor',
                plan TEXT NOT NULL DEFAULT 'free',
                trial_ends_at TEXT,
                stripe_customer_id TEXT,
                stripe_subscription_id TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                email_verified INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                last_login_at TEXT,
                session_version INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Existing installations require the same revocation counter.
        columns = {row[1] for row in c.execute("PRAGMA table_info(users)")}
        if "session_version" not in columns:
            try:
                c.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                # A concurrent bootstrap may already have applied this migration.
                if "session_version" not in {row[1] for row in c.execute("PRAGMA table_info(users)")}:
                    raise
        c.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_users_tenant ON users(tenant_id)")


# ============================================================================
# HASHING
# ============================================================================
def _hash_password(password: str) -> str:
    import bcrypt
    return bcrypt.hashpw(password.encode("utf-8"),
                         bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode("utf-8")


def _verify_password(password: str, hashed: str) -> bool:
    try:
        import bcrypt
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


# ============================================================================
# JWT
# ============================================================================
# Placeholder noti che NON devono mai firmare token reali in produzione.
_INSECURE_JWT_SECRETS = {
    "dev-insecure-secret-CHANGE-ME",
    "change-me-to-a-random-long-string",
    "",
}
_JWT_SECRET_MIN_LEN = 32


def _jwt_secret() -> str:
    """Secret HS256 per firmare i JWT.

    In produzione (auth gate attivo, demo_mode=false) un secret assente o
    debole è fatale: con HS256 chi conosce il secret forgia token arbitrari
    e impersona qualsiasi utente. Quindi secret reale obbligatorio (>=32
    byte, non placeholder), altrimenti RuntimeError bloccante.
    Non viene usato alcun fallback insicuro, neppure in demo.
    """
    s = ""
    try:
        import streamlit as st
        s = str(st.secrets.get("auth", {}).get("jwt_secret", "") or "")
    except Exception:
        s = ""
    if not s:
        s = os.environ.get("METANIQ_JWT_SECRET", "")

    if s and s not in _INSECURE_JWT_SECRETS and len(s.encode("utf-8")) >= _JWT_SECRET_MIN_LEN:
        return s

    raise RuntimeError("jwt_secret mancante o debole: serve un secret casuale di almeno 32 caratteri.")


def _encode_token(user_id: str, session_version: int = 0) -> str:
    import jwt
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "iat": now.timestamp(),
               "exp": (now + timedelta(days=_JWT_TTL_DAYS)).timestamp(),
               "sv": session_version}
    return jwt.encode(payload, _jwt_secret(), algorithm=_JWT_ALGO)


def _decode_token(token: str) -> Optional[tuple[str, int]]:
    try:
        import jwt
        payload = jwt.decode(token, _jwt_secret(), algorithms=[_JWT_ALGO],
                             options={"require": ["sub", "iat", "exp", "sv"]})
        subject, version = payload["sub"], payload["sv"]
        if not isinstance(subject, str) or not subject or type(version) is not int:
            return None
        return subject, version
    except Exception:
        return None


# ============================================================================
# DEMO MODE
# ============================================================================
_PUBLIC_DEMO_PROFILE = Path(__file__).resolve().parent.parent / ".streamlit" / "public_demo_profile.json"


def _explicit_repository_public_demo() -> bool:
    """Only a deliberately committed, exact, non-secret profile enables demo."""
    try:
        # Preserve pairs so duplicate keys (including contradictory settings)
        # cannot be silently reduced to a last-write-wins object.
        pairs = json.loads(_PUBLIC_DEMO_PROFILE.read_text(encoding="utf-8"), object_pairs_hook=lambda p: p)
        return (isinstance(pairs, list) and len(pairs) == 1
                and isinstance(pairs[0], tuple) and pairs[0][0] == "public_demo"
                and pairs[0][1] is True)
    except (OSError, UnicodeError, ValueError, TypeError):
        return False


def is_demo_mode() -> bool:
    """Explicit private setting wins; invalid/unreadable config fails closed.

    Without an auth.demo_mode setting, only the deliberately committed public
    profile can enable this repository's isolated, synthetic-data demo.
    """
    try:
        import streamlit as st
        auth_config = st.secrets.get("auth", {})
        if not isinstance(auth_config, Mapping):
            return False
        if "demo_mode" in auth_config:
            return auth_config["demo_mode"] is True
        return _explicit_repository_public_demo()
    except Exception:
        return False


# ============================================================================
# PUBLIC API
# ============================================================================
def _validate_email(email: str) -> str:
    email = email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise ValueError("Email non valida")
    return email


def _validate_password(password: str) -> None:
    if len(password) < 8:
        raise ValueError("Password deve essere almeno 8 caratteri")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password troppo lunga (max 72 byte UTF-8)")


def signup(email: str, password: str,
           full_name: str | None = None,
           company: str | None = None) -> User:
    """Crea nuovo utente. Trial Pro 14gg automatico."""
    email = _validate_email(email)
    _validate_password(password)
    init_db()
    user_id = str(uuid.uuid4())
    tenant_id = str(uuid.uuid4())  # 1 tenant per utente (per ora)
    trial_ends = (datetime.utcnow() + timedelta(days=_TRIAL_DAYS)).isoformat()
    with _conn() as c:
        try:
            c.execute("""
                INSERT INTO users (id, email, password_hash, full_name, company,
                                   tenant_id, plan, trial_ends_at, role)
                VALUES (?, ?, ?, ?, ?, ?, 'pro', ?, 'admin')
            """, (user_id, email, _hash_password(password), full_name, company,
                  tenant_id, trial_ends))
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise ValueError("Email già registrata")
            raise
    try:
        from core.audit import log as audit_log
        audit_log("user_signup", resource_type="user", resource_id=user_id,
                  user_id=user_id, tenant_id=tenant_id,
                  payload={"email": email, "plan": "pro_trial"})
    except Exception:
        pass
    return _row_to_user(_fetch_by_id(user_id))


def login(email: str, password: str) -> str:
    """Verifica credenziali, restituisce JWT. Setta session_state["_user"]."""
    email = _validate_email(email)
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM users WHERE email = ? AND is_active = 1", (email,)
        ).fetchone()
    if not row:
        raise ValueError("Credenziali non valide")
    if not _verify_password(password, row["password_hash"]):
        raise ValueError("Credenziali non valide")
    user = _row_to_user(row)
    token = _encode_token(user.id, int(row["session_version"]))
    with _conn() as c:
        c.execute("UPDATE users SET last_login_at = datetime('now') WHERE id = ?",
                  (user.id,))
    try:
        import streamlit as st
        st.session_state["_user"] = user
        st.session_state["_jwt"] = token
    except Exception:
        pass
    try:
        from core.audit import log as audit_log
        audit_log("user_login", user_id=user.id, tenant_id=user.tenant_id,
                  payload={"email": email})
    except Exception:
        pass
    return token


def logout() -> None:
    try:
        import streamlit as st
        u = st.session_state.get("_user")
        if u:
            try:
                from core.audit import log as audit_log
                audit_log("user_logout", user_id=u.id, tenant_id=u.tenant_id)
            except Exception:
                pass
        st.session_state.pop("_user", None)
        st.session_state.pop("_jwt", None)
        st.session_state.pop("_dl_unlocked", None)
        st.session_state.pop("_dl_identity", None)
    except Exception:
        pass


def current_user() -> User | None:
    """Revalidate signature, expiration, active account and revocation on every call."""
    try:
        import streamlit as st
        token = st.session_state.get("_jwt")
        decoded = _decode_token(token) if token else None
        if decoded:
            uid, version = decoded
            row = _fetch_by_id(uid)
            if row and row["is_active"] and int(row["session_version"]) == version:
                user = _row_to_user(row)
                st.session_state["_user"] = user
                return user
        st.session_state.pop("_user", None)
        st.session_state.pop("_jwt", None)
        st.session_state.pop("_dl_unlocked", None)
        st.session_state.pop("_dl_identity", None)
    except Exception:
        pass
    return None


def change_password(user_id: str, old_password: str, new_password: str) -> bool:
    actor = current_user()
    if actor is None or actor.id != user_id:
        return False
    init_db()
    _validate_password(new_password)
    with _conn() as c:
        row = c.execute("SELECT password_hash, tenant_id FROM users WHERE id = ? AND is_active = 1",
                        (user_id,)).fetchone()
        if not row or not _verify_password(old_password, row["password_hash"]):
            return False
        c.execute("UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
                  (_hash_password(new_password), user_id))
    try:
        from core.audit import log as audit_log
        audit_log("password_changed", user_id=user_id, tenant_id=row["tenant_id"])
    except Exception:
        pass
    return True


def delete_account(user_id: str, hard: bool = False) -> None:
    actor = current_user()
    if actor is None or actor.id != user_id:
        raise PermissionError("Account non autorizzato")
    if hard:
        raise PermissionError("Eliminazione definitiva: procedura amministrativa separata")
    if actor.stripe_subscription_id:
        raise ValueError("Gestire prima l’abbonamento attivo")
    init_db()
    with _conn() as c:
        row = c.execute("SELECT tenant_id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return
        if hard:
            c.execute("DELETE FROM users WHERE id = ?", (user_id,))
        else:
            c.execute("UPDATE users SET is_active = 0, session_version = session_version + 1 WHERE id = ?", (user_id,))
    try:
        from core.audit import log as audit_log
        audit_log("account_deleted", user_id=user_id, tenant_id=row["tenant_id"],
                  payload={"hard": hard})
    except Exception:
        pass


def check_and_downgrade_expired_trials() -> int:
    """Job idempotente: downgrade utenti con trial scaduto a piano 'free'.

    Da chiamare periodicamente (cron Fase 4 o lazy a ogni login). Restituisce
    il numero di utenti downgradati.
    """
    init_db()
    now_iso = datetime.utcnow().isoformat()
    with _conn() as c:
        rows = c.execute(
            "SELECT id, tenant_id FROM users WHERE plan = 'pro' "
            "AND trial_ends_at IS NOT NULL "
            "AND stripe_subscription_id IS NULL "
            "AND trial_ends_at < ?",
            (now_iso,)
        ).fetchall()
        for r in rows:
            c.execute("UPDATE users SET plan='free', trial_ends_at=NULL WHERE id=? AND plan='pro' "
                      "AND stripe_subscription_id IS NULL AND trial_ends_at < ?", (r["id"], now_iso))
    if rows:
        try:
            from core.audit import log as audit_log
            for r in rows:
                audit_log("trial_expired_downgrade",
                          user_id=r["id"], tenant_id=r["tenant_id"],
                          payload={"new_plan": "free"})
        except Exception:
            pass
    return len(rows)


def list_users() -> list[User]:
    """Tenant-scoped: never list unrelated companies from a public session."""
    actor = current_user()
    if actor is None or actor.role != "admin":
        raise PermissionError("Utente non autorizzato")
    init_db()
    with _conn() as c:
        rows = c.execute("SELECT * FROM users WHERE tenant_id = ? ORDER BY created_at DESC", (actor.tenant_id,)).fetchall()
    return [_row_to_user(r) for r in rows]


# ============================================================================
# HELPERS
# ============================================================================
def _fetch_by_id(user_id: str):
    with _conn() as c:
        return c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def _row_to_user(row) -> User:
    if row is None:
        raise ValueError("User not found")
    plan = row["plan"]
    if plan == "pro" and row["trial_ends_at"] and not row["stripe_subscription_id"]:
        try:
            end = datetime.fromisoformat(row["trial_ends_at"].replace("Z", "+00:00"))
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if end <= datetime.now(timezone.utc):
                plan = "free"
        except (TypeError, ValueError):
            plan = "free"
    return User(
        id=row["id"],
        email=row["email"],
        full_name=row["full_name"],
        company=row["company"],
        tenant_id=row["tenant_id"],
        role=row["role"],
        plan=plan,
        trial_ends_at=row["trial_ends_at"],
        stripe_customer_id=row["stripe_customer_id"],
        stripe_subscription_id=row["stripe_subscription_id"],
        is_active=bool(row["is_active"]),
        email_verified=bool(row["email_verified"]),
        created_at=row["created_at"],
    )


__all__ = [
    "User",
    "signup",
    "login",
    "logout",
    "current_user",
    "change_password",
    "delete_account",
    "list_users",
    "is_demo_mode",
    "init_db",
    "check_and_downgrade_expired_trials",
]
