"""Liens de désinscription signés (HMAC) et enregistrement dans la liste de suppression."""
from __future__ import annotations

import base64
import hashlib
import hmac

from .outils import normaliser_email


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _deb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def jeton(secret: str, email: str, prospect_id: int) -> str:
    if not secret:
        raise ValueError("SECRET_DESINSCRIPTION manquant.")
    charge = f"{int(prospect_id)}:{normaliser_email(email)}".encode()
    signature = hmac.new(secret.encode(), charge, hashlib.sha256).digest()[:18]
    return f"{_b64(charge)}.{_b64(signature)}"


def lire_jeton(secret: str, valeur: str):
    """Renvoie (prospect_id, email) si le jeton est authentique, sinon None."""
    try:
        partie, sig = (valeur or "").split(".", 1)
        charge = _deb64(partie)
        attendu = hmac.new(secret.encode(), charge, hashlib.sha256).digest()[:18]
        if not hmac.compare_digest(attendu, _deb64(sig)):
            return None
        pid, email = charge.decode().split(":", 1)
        return int(pid), email
    except Exception:   # noqa: BLE001
        return None


def lien(cfg, email: str, prospect_id: int) -> str:
    return f"{cfg.url_desinscription.rstrip('/')}/desinscription?t={jeton(cfg.secret_desinscription, email, prospect_id)}"


def desinscrire(base, secret: str, valeur: str, source: str = "lien"):
    """Enregistre la désinscription. Renvoie l'email, ou None si le jeton est invalide."""
    lu = lire_jeton(secret, valeur)
    if not lu:
        return None
    pid, email = lu
    if base.supprimer_email(email, "desinscription", source):
        base.evenement(f"Désinscription de {email} ({source})", "info")
    return email
