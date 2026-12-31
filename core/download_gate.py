# -*- coding: utf-8 -*-
# Copyright (c) 2026 Carlo Sicurini. All Rights Reserved.
# Metan.iQ - Biometano GHG Optimizer (DM 2022 / RED III)
# Proprietary and confidential. See LICENSE for terms.
# Commercial licensing: carlo.sicurini@gmail.com
"""core/download_gate.py — Identificazione richiesta per scaricare i report.

Modello scelto: **app aperta, report identificati**. Chiunque puo' usare il
simulatore; per portarsi via un deliverable (PDF, Excel, PPTX, dossier OdC)
si lasciano nome, email e azienda. Chi ha un interesse reale si identifica,
il curioso guarda e basta.

Perche' NON un account con password: su Streamlit Community Cloud il
filesystem e' effimero, quindi la tabella utenti di `core/auth.py` si azzera
a ogni riciclo del container. Un utente che si registra oggi non riuscirebbe
piu' ad accedere domani. Il form di contatto ottiene lo stesso risultato
(sapere chi scarica) senza promettere una persistenza che l'infrastruttura
non garantisce.

Dove finiscono i contatti (canali cumulativi):

  1. email     DEFAULT, nessuna configurazione: formsubmit.co inoltra il
               contatto alla casella di ``core.leads.CONTACT_EMAIL``. Va
               attivato una sola volta cliccando il link "Activate Form"
               che il servizio manda al proprietario della casella.
  2. webhook   ``st.secrets["leads"]["webhook_url"]`` -> POST JSON. Funziona
               con Zapier, Make, n8n, Discord (payload convertito in embed),
               Slack, un bot Telegram...
  3. Supabase  ``st.secrets["leads"]["supabase_url"]`` + ``["service_key"]``
  4. SQLite    via ``core.leads.log_lead`` — best effort, si perde al riciclo

`deliver()` riporta quali canali hanno funzionato: `persisted` distingue
"raccolto" da "recapitato davvero". Con il solo SQLite il contatto si perde
al riavvio del container.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from core.logging_setup import get_logger

_LOG = get_logger(__name__)

_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
_TIMEOUT_S = 4.0
_APP_URL = "https://appco-6lmzj97bbbw8ndlwnvnocf.streamlit.app"

# chiavi di sessione
_SS_UNLOCKED = "_dl_unlocked"
_SS_IDENTITY = "_dl_identity"


@dataclass
class Identity:
    name: str
    email: str
    company: str = ""

    def as_dict(self) -> dict:
        return {"name": self.name, "email": self.email, "company": self.company}


# ============================================================================
# CONFIGURAZIONE
# ============================================================================
def _secrets(section: str) -> dict:
    try:
        import streamlit as st
        return dict(st.secrets.get(section, {}) or {})
    except Exception:
        return {}


def gate_enabled() -> bool:
    """Attivo di default. Si disattiva con [auth] gate_downloads = false."""
    val = _secrets("auth").get("gate_downloads", True)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() not in ("0", "false", "no", "off")


# ============================================================================
# STATO DI SESSIONE
# ============================================================================
def _session():
    import streamlit as st
    return st.session_state


def is_unlocked() -> bool:
    """True se l'utente si e' gia' identificato, o se il gate e' disattivo.

    Vale anche l'utente autenticato con `core.auth`, quando l'auth e' attiva.
    """
    if not gate_enabled():
        return True
    try:
        if _session().get(_SS_UNLOCKED):
            return True
    except Exception:
        return False  # gate attivo: errore di sessione non autorizza accesso
    try:
        from core.auth import current_user, is_demo_mode
        if is_demo_mode() is True:
            return False
        if current_user() is not None:
            return True
    except Exception:
        pass
    return False


def current_identity() -> Identity | None:
    try:
        data = _session().get(_SS_IDENTITY)
    except Exception:
        return None
    return Identity(**data) if isinstance(data, dict) else None


def validate(name: str, email: str) -> str | None:
    """Ritorna il messaggio d'errore, o None se i dati vanno bene."""
    if not (name or "").strip():
        return "Inserisci nome e cognome."
    if not (email or "").strip():
        return "Inserisci un'email."
    if not _EMAIL_RE.match((email or "").strip()):
        return "L'email non sembra valida."
    return None


# ============================================================================
# RECAPITO DEI CONTATTI
# ============================================================================
def _is_discord(url: str) -> bool:
    return "discord.com/api/webhooks" in url or "discordapp.com/api/webhooks" in url


def _discord_payload(payload: dict) -> dict:
    """Discord non accetta JSON arbitrario: vuole `content` o `embeds`.

    Si costruisce un embed leggibile nel canale, con i colori del brand.
    """
    fields = [
        {"name": "Nome", "value": payload.get("name") or "—", "inline": True},
        {"name": "Email", "value": payload.get("email") or "—", "inline": True},
        {"name": "Azienda / Impianto",
         "value": payload.get("company") or "—", "inline": False},
        {"name": "Documento",
         "value": payload.get("document") or "—", "inline": False},
    ]
    return {
        "username": "Metan.iQ",
        "embeds": [{
            "title": "📥 Nuovo download report",
            "color": 0xF59E0B,          # amber del brand
            "fields": fields,
            "timestamp": payload.get("created_at"),
            "footer": {"text": "metaniq · download_gate"},
        }],
    }


def _post_webhook(payload: dict) -> bool:
    url = str(_secrets("leads").get("webhook_url", "") or "").strip()
    if not url:
        return False
    body = _discord_payload(payload) if _is_discord(url) else payload
    try:
        import requests
        r = requests.post(url, json=body, timeout=_TIMEOUT_S)
        return r.status_code < 300
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("download_gate: webhook fallito (%s)", type(exc).__name__)
        return False


def _post_formsubmit(payload: dict) -> bool:
    """Recapito via email SENZA account ne' chiavi (formsubmit.co).

    Il servizio accetta un POST verso l'indirizzo del destinatario e gli
    inoltra il contenuto per email. Alla primissima richiesta manda al
    proprietario della casella un messaggio "Activate Form": finche' quel
    link non viene cliccato risponde success=false, e qui lo si tratta come
    "non ancora recapitato" invece di dichiarare un falso successo.

    Serve un Referer valido: senza, il servizio scambia la chiamata per una
    pagina HTML aperta da disco e rifiuta.
    """
    cfg = _secrets("leads")
    if cfg.get("allow_email_delivery") is not True or str(cfg.get("disable_email", "")).strip().lower() in ("1", "true", "yes"):
        return False
    # Sotto pytest non si spedisce nulla: la suite esercita il gate decine di
    # volte e riempirebbe la casella del Titolare di email di prova.
    # Override esplicito con METANIQ_LEADS_EMAIL_REMOTE=1.
    if (os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("METANIQ_LEADS_EMAIL_REMOTE", "").lower()
            not in ("1", "true", "yes")):
        return False
    to = str(cfg.get("email", "") or "").strip()
    if not to:
        return False
    try:
        import requests
        r = requests.post(
            f"https://formsubmit.co/ajax/{to}",
            json={
                "_subject": f"Metan.iQ · download: {payload.get('document') or 'report'}",
                "_template": "table",
                "_captcha": "false",
                "Nome": payload.get("name") or "",
                "Email": payload.get("email") or "",
                "Azienda / Impianto": payload.get("company") or "",
                "Documento": payload.get("document") or "",
                "Data (UTC)": payload.get("created_at") or "",
            },
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Referer": _APP_URL + "/",
                "Origin": _APP_URL,
            },
            timeout=_TIMEOUT_S,
        )
        if r.status_code >= 300:
            return False
        body = r.json() if r.content else {}
        ok = str(body.get("success", "")).lower() == "true"
        if not ok and "activ" in str(body.get("message", "")).lower():
            _LOG.warning(
                "download_gate: formsubmit in attesa di attivazione — "
                "cliccare il link 'Activate Form' ricevuto su %s", to
            )
        return ok
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("download_gate: formsubmit fallito (%s)", type(exc).__name__)
        return False


def _post_supabase(payload: dict) -> bool:
    cfg = _secrets("leads")
    url = str(cfg.get("supabase_url", "") or "").strip()
    key = str(cfg.get("service_key", "") or "").strip()
    if not (url and key):
        return False
    try:
        import requests
        r = requests.post(
            url.rstrip("/") + "/rest/v1/leads",
            headers={"apikey": key, "Authorization": f"Bearer {key}",
                     "Content-Type": "application/json",
                     "Prefer": "return=minimal"},
            json=payload,
            timeout=_TIMEOUT_S,
        )
        return r.status_code < 300
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("download_gate: supabase lead fallito (%s)", type(exc).__name__)
        return False


def deliver(identity: Identity, document: str) -> dict:
    """Recapita il contatto su tutti i canali configurati.

    Ritorna quali hanno funzionato: serve a distinguere "raccolto ma
    volatile" da "raccolto e recapitato".
    """
    from core.auth import is_demo_mode
    if is_demo_mode() is True:
        return {key: False for key in ("webhook", "email", "supabase", "sqlite", "persisted")}
    payload = {
        **identity.as_dict(),
        "document": document,
        "source": "download_gate",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    external = _secrets("leads").get("allow_external_delivery") is True
    out = {
        "webhook": _post_webhook(payload) if external else False,
        "email": _post_formsubmit(payload) if external else False,
        "supabase": _post_supabase(payload) if external else False,
        "sqlite": False,
    }
    try:
        from core import leads
        out["sqlite"] = bool(leads.log_lead(
            name=identity.name, email=identity.email, company=identity.company,
            message=f"Download: {document}", source="download_gate",
        ))
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("download_gate: log locale fallito (%s)", type(exc).__name__)
    out["persisted"] = out["webhook"] or out["email"] or out["supabase"]
    return out


def unlock(name: str, email: str, company: str = "", document: str = "") -> tuple[bool, str]:
    """Valida, recapita il contatto e sblocca i download della sessione."""
    err = validate(name, email)
    if err:
        return False, err
    ident = Identity(name.strip(), email.strip(), (company or "").strip())
    deliver(ident, document or "n/d")
    try:
        _session()[_SS_UNLOCKED] = True
        _session()[_SS_IDENTITY] = ident.as_dict()
    except Exception:
        return False, "Impossibile registrare lo sblocco della sessione."
    return True, ""


__all__ = [
    "Identity",
    "gate_enabled",
    "is_unlocked",
    "current_identity",
    "validate",
    "deliver",
    "unlock",
]
