"""Requêtes DNS via la commande `dig` (présente sur macOS et la plupart des Linux)."""
from __future__ import annotations

import re
import shutil
import subprocess


def disponible() -> bool:
    return shutil.which("dig") is not None


def _dig(nom: str, type_: str):
    if not disponible():
        return None
    try:
        r = subprocess.run(["dig", "+short", "+time=3", "+tries=1", type_, nom],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


def txt(nom: str):
    """Enregistrements TXT (les morceaux entre guillemets sont recollés). None si DNS indisponible."""
    lignes = _dig(nom, "TXT")
    if lignes is None:
        return None
    return ["".join(re.findall(r'"((?:[^"\\]|\\.)*)"', l)) for l in lignes if '"' in l]


def mx(nom: str):
    return _dig(nom, "MX")


def domaine_recoit_mail(domaine: str):
    """True / False, ou None si on ne peut pas savoir."""
    enregistrements = mx(domaine)
    if enregistrements is None:
        return None
    if enregistrements:
        return not all(e.split()[-1] == "." for e in enregistrements)   # « Null MX » = refuse le courrier
    a = _dig(domaine, "A")
    return None if a is None else bool(a)
