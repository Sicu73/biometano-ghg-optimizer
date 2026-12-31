# -*- coding: utf-8 -*-
# Copyright (c) 2026 Carlo Sicurini. All Rights Reserved.
# Metan.iQ - Biometano GHG Optimizer (DM 2022 / RED III)
# Proprietary and confidential. See LICENSE for terms.
# Commercial licensing: carlo.sicurini@gmail.com
"""core/billing.py — Stripe billing wrapper (Fase 2.3 IMPLEMENTATA).

Sicurezza: nessuna chiamata Stripe se `secret_key` non è configurata in
`st.secrets["stripe"]["secret_key"]`. L'app funziona normalmente senza Stripe
(piano gratis di default per tutti).

Piani definiti in `legal/PRICING.md`:
  - free: 1 impianto, 10 mesi storia, export con watermark
  - pro: 49€/mese o 490€/anno
  - enterprise: 199€/mese o 1.990€/anno

API:
  is_configured() -> bool
  start_checkout(user, plan, cycle) -> str (URL Stripe Checkout)
  open_customer_portal(user) -> str (URL Stripe Portal)
  handle_webhook(payload, signature) -> dict (evento processato)
  cancel_subscription(user)
  get_subscription_status(user) -> dict
  feature_enabled(user, feature) -> bool

Per attivare:
1. Crea account Stripe → Dashboard → API keys → copia Secret key
2. Crea 4 prezzi su Stripe Dashboard → Products:
   - Pro Monthly  49€/mese
   - Pro Yearly   490€/anno
   - Enterprise Monthly  199€/mese
   - Enterprise Yearly   1990€/anno
3. Crea webhook endpoint → copia signing secret
4. Streamlit Cloud Secrets:
   [stripe]
   secret_key = "sk_live_..."
   publishable_key = "pk_live_..."
   webhook_secret = "whsec_..."
   price_pro_monthly = "price_xxx"
   price_pro_yearly = "price_xxx"
   price_enterprise_monthly = "price_xxx"
   price_enterprise_yearly = "price_xxx"
"""
from __future__ import annotations

from typing import Literal
from contextlib import closing
from datetime import datetime, timezone

Plan = Literal["free", "pro", "enterprise"]
BillingCycle = Literal["monthly", "yearly"]


# Feature gates per piano (single source of truth — usata nel codice app
# per gate condizionali: `if feature_enabled(user, 'lp_optimizer'): ...`)
PLAN_FEATURES: dict[Plan, set[str]] = {
    "free": {
        "basic_kpis", "daily_input", "monthly_calc",
    },
    "pro": {
        "basic_kpis", "daily_input", "monthly_calc",
        "unlimited_history", "all_exports", "bmt_override",
        "emission_override", "lp_optimizer", "business_plan",
        "comparison_standard_analysis", "audit_log_view", "email_support",
    },
    "enterprise": {
        "basic_kpis", "daily_input", "monthly_calc",
        "unlimited_history", "all_exports", "bmt_override",
        "emission_override", "lp_optimizer", "business_plan",
        "comparison_standard_analysis", "audit_log_view", "email_support",
        "multi_plant", "multi_user", "api_rest", "webhooks",
        "white_label", "sla_995", "priority_support",
    },
}


# ============================================================================
# CONFIG ACCESS (graceful)
# ============================================================================
def _cfg() -> dict:
    try:
        import streamlit as st
        return dict(st.secrets.get("stripe", {}))
    except Exception:
        return {}


def is_configured() -> bool:
    """True se la secret_key Stripe è settata e non vuota."""
    return bool(_cfg().get("secret_key"))


def _stripe():
    """Restituisce il modulo stripe configurato, o solleva RuntimeError."""
    if not is_configured():
        raise RuntimeError("Stripe non configurato. Vedi core/billing.py docstring.")
    import stripe as stripe_mod
    stripe_mod.api_key = _cfg()["secret_key"]
    return stripe_mod


def _price_id(plan: Plan, cycle: BillingCycle) -> str:
    if plan == "free":
        raise ValueError("Free plan non ha price_id")
    key = f"price_{plan}_{cycle}"
    pid = _cfg().get(key)
    if not pid:
        raise ValueError(f"Manca {key} nei secrets Stripe")
    return str(pid)


# ============================================================================
# FEATURE GATES
# ============================================================================
def feature_enabled(user, feature: str) -> bool:
    """True se il piano dell'utente include la feature."""
    if user is None or not getattr(user, "is_active", False):
        return False
    plan = getattr(user, "plan", "free")
    if plan == "pro" and not getattr(user, "stripe_subscription_id", None):
        trial_end = getattr(user, "trial_ends_at", None)
        if trial_end:
            try:
                end = datetime.fromisoformat(trial_end.replace("Z", "+00:00"))
                if end.tzinfo is None:
                    end = end.replace(tzinfo=timezone.utc)
                if end <= datetime.now(timezone.utc):
                    plan = "free"
            except (TypeError, ValueError):
                plan = "free"
    return feature in PLAN_FEATURES.get(plan, set())


def _authenticated_user(user):
    from core import auth
    actor = auth.current_user()
    if actor is None or getattr(user, "id", None) != actor.id:
        raise PermissionError("Account non autorizzato")
    return actor


# ============================================================================
# CHECKOUT FLOW
# ============================================================================
def start_checkout(user, plan: Plan, cycle: BillingCycle = "monthly",
                    success_url: str = "", cancel_url: str = "") -> str:
    """Crea sessione Stripe Checkout. Restituisce URL di redirect."""
    user = _authenticated_user(user)
    if plan not in ("pro", "enterprise") or cycle not in ("monthly", "yearly"):
        raise ValueError("Piano o ciclo non valido")
    stripe = _stripe()
    price_id = _price_id(plan, cycle)
    # Riusa stripe_customer_id se esiste, altrimenti crea
    customer_id = getattr(user, "stripe_customer_id", None)
    if not customer_id:
        customer = stripe.Customer.create(
            email=user.email,
            name=user.full_name or "",
            metadata={"user_id": user.id, "tenant_id": user.tenant_id},
        )
        customer_id = customer.id
        _persist_customer_id(user.id, customer_id)
    session = stripe.checkout.Session.create(
        customer=customer_id,
        mode="subscription",
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=success_url or "https://appco-6lmzj97bbbw8ndlwnvnocf.streamlit.app/?checkout=success",
        cancel_url=cancel_url or "https://appco-6lmzj97bbbw8ndlwnvnocf.streamlit.app/?checkout=cancel",
        metadata={"user_id": user.id, "tenant_id": user.tenant_id, "plan": plan},
        subscription_data={
            "metadata": {"user_id": user.id, "tenant_id": user.tenant_id, "plan": plan},
        },
        allow_promotion_codes=True,
    )
    try:
        from core.audit import log as audit_log
        audit_log("subscription_checkout_started", user_id=user.id,
                  tenant_id=user.tenant_id,
                  payload={"plan": plan, "cycle": cycle, "session_id": session.id})
    except Exception:
        pass
    return session.url


def open_customer_portal(user, return_url: str = "") -> str:
    """URL Stripe Customer Portal per gestione abbonamento."""
    user = _authenticated_user(user)
    if not getattr(user, "stripe_customer_id", None):
        raise ValueError("Utente senza stripe_customer_id (mai sottoscritto)")
    stripe = _stripe()
    portal = stripe.billing_portal.Session.create(
        customer=user.stripe_customer_id,
        return_url=return_url or "https://appco-6lmzj97bbbw8ndlwnvnocf.streamlit.app/",
    )
    return portal.url


# ============================================================================
# WEBHOOK HANDLER
# ============================================================================
def handle_webhook(payload: bytes, signature: str) -> dict:
    """Verifica firma e dispatcha evento Stripe.

    Da chiamare da un endpoint HTTP POST (FastAPI sidecar per Fase 4, o
    Streamlit query_params hack come fallback).
    """
    if not is_configured():
        raise RuntimeError("Stripe non configurato")
    import stripe as stripe_mod
    stripe_mod.api_key = _cfg()["secret_key"]
    secret = _cfg().get("webhook_secret")
    if not secret:
        raise ValueError("webhook_secret mancante nei secrets")
    try:
        event = stripe_mod.Webhook.construct_event(payload, signature, secret)
    except Exception as exc:
        raise ValueError(f"Webhook signature non valida: {exc}")

    et = event["type"]
    ev_id = event.get("id")
    if not ev_id:
        raise ValueError("Evento Stripe senza id")
    created = event.get("created")
    if type(created) is not int:
        raise ValueError("Evento Stripe senza timestamp valido")
    data = event["data"]["object"]
    from core import auth
    auth.init_db()
    # Deduplication and plan change are one SQLite transaction. If a change
    # fails, rollback the receipt so a Stripe retry can process it again.
    with closing(auth._conn()) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("CREATE TABLE IF NOT EXISTS processed_stripe_events ("
                      "id TEXT PRIMARY KEY, type TEXT, processed_at TEXT DEFAULT (datetime('now')))")
            c.execute("CREATE TABLE IF NOT EXISTS stripe_user_event_clock ("
                      "user_id TEXT PRIMARY KEY, created INTEGER NOT NULL)")
            if not _claim_event(c, ev_id, et):
                c.commit()
                return {"received": True, "type": et, "id": ev_id, "duplicate": True}
            if et == "checkout.session.completed":
                # Completion alone need not mean paid: subscription events
                # are authoritative for access; do not grant based on checkout metadata.
                pass
            elif et in ("customer.subscription.created", "customer.subscription.updated",
                        "customer.subscription.deleted"):
                _apply_subscription_event(c, data, created, et == "customer.subscription.deleted")
            c.commit()
        except Exception:
            c.rollback()
            raise
    try:
        from core.audit import log as audit_log
        audit_log(f"stripe.{et}", resource_type="stripe_event", resource_id=ev_id,
                  payload={"type": et})
    except Exception:
        pass
    return {"received": True, "type": et, "id": ev_id}


def _claim_event(c, event_id: str, event_type: str) -> bool:
    cur = c.execute("INSERT OR IGNORE INTO processed_stripe_events (id, type) VALUES (?, ?)",
                    (event_id, event_type))
    return cur.rowcount > 0


def _apply_subscription_event(c, sub, created: int, deleted: bool) -> None:
    metadata = sub.get("metadata") or {}
    user_id = metadata.get("user_id")
    customer_id = sub.get("customer")
    sub_id = sub.get("id")
    if not (user_id and customer_id and sub_id):
        raise ValueError("Evento abbonamento senza riferimenti obbligatori")
    row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError("Utente Stripe non trovato")
    if row["stripe_customer_id"] != customer_id or metadata.get("tenant_id") != row["tenant_id"]:
        raise ValueError("Evento Stripe non corrispondente all'account")
    clock = c.execute("SELECT created FROM stripe_user_event_clock WHERE user_id = ?", (user_id,)).fetchone()
    if clock and created < clock["created"]:
        return
    status = sub.get("status")
    plan = metadata.get("plan")
    if plan not in ("pro", "enterprise"):
        raise ValueError("Piano Stripe non riconosciuto")
    # Grant only paid/trialing statuses; preserve the pre-existing documented
    # grace for an already active past_due subscription, not a new account.
    if deleted or status in ("canceled", "unpaid", "incomplete_expired", "paused", "incomplete"):
        if row["stripe_subscription_id"] not in (None, sub_id):
            return  # old subscription must not cancel a newer one
        new_plan, new_sub = "free", None if deleted or status in ("canceled", "incomplete_expired") else sub_id
    elif status in ("active", "trialing"):
        prices = {str(v): key.split("_")[1] for key, v in _cfg().items()
                  if key in ("price_pro_monthly", "price_pro_yearly",
                             "price_enterprise_monthly", "price_enterprise_yearly") and v}
        items = (sub.get("items") or {}).get("data", [])
        if len(items) != 1:
            raise ValueError("Prezzo Stripe non univoco")
        price = items[0].get("price") or {}
        if prices.get(str(price.get("id", ""))) != plan:
            raise ValueError("Prezzo Stripe non coerente con il piano")
        if status == "trialing" and (not isinstance(sub.get("trial_end"), (int, float)) or sub["trial_end"] <= datetime.now(timezone.utc).timestamp()):
            raise ValueError("Trial Stripe scaduto o privo di termine")
        new_plan, new_sub = plan, sub_id
    elif status == "past_due" and row["stripe_subscription_id"] == sub_id and row["plan"] in ("pro", "enterprise"):
        new_plan, new_sub = row["plan"], sub_id
    else:
        new_plan, new_sub = "free", sub_id
    # Timestamp granularity is one second. A conflicting event at an equal
    # timestamp cannot be safely ordered: refuse to re-grant a revoked plan.
    if clock and created == clock["created"] and row["plan"] == "free" and new_plan != "free":
        raise RuntimeError("Eventi Stripe concorrenti: riconciliazione necessaria")
    _update_user_plan(c, user_id, plan=new_plan, subscription_id=new_sub,
                      trial_ends_at=None)
    c.execute("INSERT INTO stripe_user_event_clock(user_id, created) VALUES (?, ?) "
              "ON CONFLICT(user_id) DO UPDATE SET created=excluded.created", (user_id, created))


# ============================================================================
# DB HELPERS (SQLite via core.auth)
# ============================================================================
def _persist_customer_id(user_id: str, customer_id: str) -> None:
    from core import auth
    with closing(auth._conn()) as c:
        cur = c.execute("UPDATE users SET stripe_customer_id = ? WHERE id = ?",
                        (customer_id, user_id))
        if cur.rowcount != 1:
            raise RuntimeError("Impossibile salvare il cliente Stripe")


def _update_user_plan(c, user_id: str, *, plan: str, subscription_id: str | None,
                      trial_ends_at: str | None) -> None:
    cur = c.execute("UPDATE users SET plan=?, stripe_subscription_id=?, trial_ends_at=? WHERE id=?",
                    (plan, subscription_id, trial_ends_at, user_id))
    if cur.rowcount != 1:
        raise RuntimeError("Impossibile aggiornare il piano Stripe")


# ============================================================================
# STATUS
# ============================================================================
def get_subscription_status(user) -> dict:
    """Stato abbonamento sintetico, OK anche senza Stripe."""
    plan = getattr(user, "plan", "free")
    trial_ends = getattr(user, "trial_ends_at", None)
    sub_id = getattr(user, "stripe_subscription_id", None)
    return {
        "plan": plan,
        "trial_ends_at": trial_ends,
        "subscription_id": sub_id,
        "stripe_configured": is_configured(),
    }


def cancel_subscription(user) -> None:
    """Cancella abbonamento alla fine del periodo già pagato."""
    user = _authenticated_user(user)
    if not getattr(user, "stripe_subscription_id", None):
        raise ValueError("Nessun abbonamento da annullare")
    stripe = _stripe()
    result = stripe.Subscription.modify(user.stripe_subscription_id, cancel_at_period_end=True)
    if not result.get("cancel_at_period_end"):
        raise RuntimeError("Annullamento dell’abbonamento non confermato")
    try:
        from core.audit import log as audit_log
        audit_log("subscription_cancellation_requested", user_id=user.id,
                  tenant_id=user.tenant_id,
                  payload={"subscription_id": user.stripe_subscription_id})
    except Exception:
        pass


__all__ = [
    "Plan", "BillingCycle", "PLAN_FEATURES",
    "is_configured", "feature_enabled",
    "start_checkout", "open_customer_portal", "handle_webhook",
    "cancel_subscription", "get_subscription_status",
]
