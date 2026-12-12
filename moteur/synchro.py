"""Synchronisation des désinscriptions faites sur la page en ligne (Cloudflare Worker, DESINSCRIPTION_MODE=worker).

Le Worker garde la liste des adresses désinscrites ; l'application la recopie dans sa liste de suppression locale
(toutes les 5 minutes et avant chaque envoi). Si la dernière synchronisation réussie date de plus de 30 minutes,
le moteur n'envoie RIEN : on ne risque pas d'écrire à quelqu'un qui s'est désinscrit pendant une panne.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import timedelta

from .outils import depuis_iso, email_valide, iso, maintenant, normaliser_email

PERIODE = timedelta(minutes=5)
FRAICHEUR_MAX = timedelta(minutes=30)


def actif(cfg) -> bool:
    return cfg.desinscription_mode == "worker"


def url_liste(cfg) -> str:
    return cfg.url_desinscription.rstrip("/") + "/api/desinscrits"


def recuperer(cfg, ouvrir=urllib.request.urlopen) -> list:
    req = urllib.request.Request(url_liste(cfg), headers={
        "Authorization": f"Bearer {cfg.desinscription_jeton_synchro}", "Accept": "application/json",
        "User-Agent": "EmailingB2B-synchro/1.0"})
    try:
        with ouvrir(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("jeton de synchronisation refusé" if e.code == 401 else f"erreur {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"page de désinscription injoignable ({getattr(e, 'reason', e)})") from None
    return data.get("desinscrits") or []


def synchroniser(base, cfg, now=None, ouvrir=urllib.request.urlopen) -> dict:
    now = now or maintenant()
    base.etat_set("synchro_desinscription_essai", iso(now))
    try:
        liste = recuperer(cfg, ouvrir)
    except RuntimeError as e:
        base.etat_set("synchro_desinscription_erreur", str(e))
        raise
    nouveaux = 0
    for d in liste:
        email = normaliser_email(d.get("email", ""))
        if email_valide(email) and base.supprimer_email(email, "desinscription", f"page en ligne · {d.get('source', '')}".strip(" ·"), now):
            nouveaux += 1
            base.evenement(f"Désinscription de {email} (page en ligne)", "info", None, now)
    base.etat_set("synchro_desinscription_ok", iso(now))
    base.etat_set("synchro_desinscription_erreur", "")
    return {"recus": len(liste), "nouveaux": nouveaux}


def a_jour(base, cfg, now, ouvrir=urllib.request.urlopen) -> bool:
    """True si la liste locale reflète la page en ligne (synchronise si besoin). Toujours True en mode local."""
    if not actif(cfg):
        return True
    essai = base.etat_get("synchro_desinscription_essai")
    if not essai or now - depuis_iso(essai) >= PERIODE:
        try:
            synchroniser(base, cfg, now, ouvrir)
        except RuntimeError as e:
            if base.etat_get("synchro_desinscription_alerte") != essai:
                base.evenement(f"Synchronisation des désinscriptions impossible : {e}", "alerte", None, now)
                base.etat_set("synchro_desinscription_alerte", essai or "")
    ok = base.etat_get("synchro_desinscription_ok")
    return bool(ok) and now - depuis_iso(ok) < FRAICHEUR_MAX
