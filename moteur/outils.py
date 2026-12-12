"""Petites fonctions partagées : emails, dates, texte."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

EMAIL_RE = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.[a-z]{2,}$"
)


def normaliser_email(valeur: str) -> str:
    v = (valeur or "").strip().lower()
    if v.startswith("mailto:"):
        v = v[len("mailto:"):]
    return v


def email_valide(valeur: str) -> bool:
    v = valeur or ""
    return (
        len(v) <= 254
        and ".." not in v
        and not v.startswith(".")
        and ".@" not in v
        and bool(EMAIL_RE.match(v))
    )


def maintenant() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """Date UTC au format ISO, comparable en tant que texte."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def depuis_iso(valeur: str) -> datetime:
    return datetime.fromisoformat(valeur)


def sans_accents(texte: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texte or "") if unicodedata.category(c) != "Mn"
    )
