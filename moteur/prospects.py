"""Gestion des prospects : import CSV (export de prospecteur), édition, éligibilité."""
from __future__ import annotations

import csv
import io
import re

from .outils import email_valide, iso, maintenant, normaliser_email, sans_accents

# En-têtes acceptés (comparés sans accents ni ponctuation)
ALIAS = {
    "email": ["email", "e-mail", "mail", "adresse email", "adresse mail", "adresse e-mail", "courriel"],
    "prenom": ["prenom", "prénom", "first name", "firstname", "prenom du contact"],
    "entreprise": ["nom", "entreprise", "societe", "société", "raison sociale", "nom entreprise", "company"],
    "ville": ["ville", "commune", "city"],
    "metier": ["metier", "métier"],
    "type": ["type"],
    "site": ["site", "site web", "website"],
    "maps": ["lien maps", "google maps", "maps"],
    "message_perso": ["message", "message perso", "message personnalise", "message personnalisé", "accroche"],
    "statut_crm": ["statut"],
    "source": ["source"],
}


def _norm(entete: str) -> str:
    t = sans_accents(entete).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


_INDEX = {_norm(a): canon for canon, alias in ALIAS.items() for a in alias}

CHAMPS_EDITABLES = ("prenom", "email", "message_perso", "entreprise", "ville", "metier")


def lire_csv(texte: str):
    texte = texte.lstrip("﻿")
    premiere = texte.split("\n", 1)[0]
    delim = ";" if premiere.count(";") >= premiere.count(",") else ","
    lecteur = csv.reader(io.StringIO(texte), delimiter=delim)
    entetes = next(lecteur, None)
    if not entetes:
        raise ValueError("Le fichier est vide.")
    colonnes = {}
    for i, h in enumerate(entetes):
        canon = _INDEX.get(_norm(h))
        if canon and canon not in colonnes.values():
            colonnes[i] = canon
    if "entreprise" not in colonnes.values():
        raise ValueError("Colonne « Nom » ou « Entreprise » introuvable dans le CSV.")
    for num, ligne in enumerate(lecteur, start=2):
        if not any(c.strip() for c in ligne):
            continue
        yield num, {canon: ligne[i].strip() for i, canon in colonnes.items() if i < len(ligne)}


def importer_csv(base, texte: str, quand=None) -> dict:
    now = iso(quand or maintenant())
    rapport = {"crees": 0, "maj": 0, "inchanges": 0, "ignores": [], "emails_invalides": [], "doublons": []}
    for num, d in lire_csv(texte):
        entreprise = d.get("entreprise", "")
        if not entreprise:
            rapport["ignores"].append(f"Ligne {num} : pas de nom d'entreprise")
            continue
        if "refus" in sans_accents(d.get("statut_crm", "")).lower():
            rapport["ignores"].append(f"{entreprise} : statut « Refus » dans le CRM, non importé")
            continue
        email = normaliser_email(d.get("email", ""))
        if email and not email_valide(email):
            rapport["emails_invalides"].append(f"{entreprise} : « {email} »")
            email = ""
        place = re.search(r"query_place_id=([^&\s]+)", d.get("maps", ""))
        ville = d.get("ville", "")
        if place:
            cle = "place:" + place.group(1)
        elif email:
            cle = "email:" + email
        else:
            cle = "nom:" + _norm(entreprise + " " + ville)
        champs = {
            "entreprise": entreprise,
            "prenom": d.get("prenom", ""),
            "email": email,
            "ville": ville,
            "metier": d.get("metier", ""),
            "type": d.get("type", ""),
            "site": d.get("site", ""),
            "message_perso": d.get("message_perso", ""),
            "source": d.get("source") or ("Google Maps" if place else "import CSV"),
        }
        with base.tx() as c:
            existant = c.execute("SELECT * FROM prospects WHERE cle = ?", (cle,)).fetchone()
            if email:
                autre = c.execute("SELECT entreprise FROM prospects WHERE email = ? AND cle <> ?", (email, cle)).fetchone()
                if autre:
                    rapport["doublons"].append(f"{entreprise} : {email} déjà utilisé par « {autre['entreprise']} »")
                    champs["email"] = ""
            if existant:
                # Le CSV ne remplit que les champs vides : une saisie faite dans l'interface n'est jamais écrasée
                maj = {k: v for k, v in champs.items() if v and not existant[k]}
                if maj:
                    cols = ", ".join(f"{k} = ?" for k in maj)
                    c.execute(f"UPDATE prospects SET {cols}, maj_le = ? WHERE id = ?", (*maj.values(), now, existant["id"]))
                    rapport["maj"] += 1
                else:
                    rapport["inchanges"] += 1
            else:
                cols = ", ".join(champs)
                c.execute(f"INSERT INTO prospects (cle, {cols}, cree_le, maj_le) VALUES (?, {', '.join('?' * len(champs))}, ?, ?)",
                          (cle, *champs.values(), now, now))
                rapport["crees"] += 1
    return rapport


def lister(base) -> list:
    return base.q(
        """SELECT p.*, s.motif AS supprime
             FROM prospects p LEFT JOIN suppression s ON p.email <> '' AND s.email = p.email
            ORDER BY p.entreprise COLLATE NOCASE"""
    )


def modifier(base, prospect_id: int, champs: dict, quand=None) -> dict:
    p = base.q1("SELECT * FROM prospects WHERE id = ?", (prospect_id,))
    if not p:
        raise ValueError("Prospect introuvable.")
    maj = {k: str(v).strip() for k, v in champs.items() if k in CHAMPS_EDITABLES}
    if "entreprise" in maj and not maj["entreprise"]:
        raise ValueError("Le nom de l'entreprise est obligatoire.")
    if "email" in maj:
        e = normaliser_email(maj["email"])
        if e and not email_valide(e):
            raise ValueError(f"Adresse email invalide : « {e} »")
        if e:
            autre = base.q1("SELECT entreprise FROM prospects WHERE email = ? AND id <> ?", (e, prospect_id))
            if autre:
                raise ValueError(f"{e} est déjà utilisée par « {autre['entreprise']} ».")
        maj["email"] = e
        if e != p["email"] and p["statut"] == "invalide":
            maj["statut"] = "actif"      # nouvelle adresse : on lui redonne sa chance
            maj["note_statut"] = ""
    if not maj:
        return p
    cols = ", ".join(f"{k} = ?" for k in maj)
    base.ex(f"UPDATE prospects SET {cols}, maj_le = ? WHERE id = ?", (*maj.values(), iso(quand or maintenant()), prospect_id))
    return base.q1("SELECT * FROM prospects WHERE id = ?", (prospect_id,))


def changer_statut(base, prospect_id: int, statut: str, note: str = "", quand=None) -> None:
    if statut not in ("actif", "repondu", "invalide"):
        raise ValueError("Statut inconnu.")
    base.ex("UPDATE prospects SET statut = ?, note_statut = ?, maj_le = ? WHERE id = ?",
            (statut, note, iso(quand or maintenant()), prospect_id))


def raison_exclusion(p: dict, supprime: bool) -> str:
    """Pourquoi ce prospect ne peut pas recevoir d'email ('' s'il le peut)."""
    if not p.get("email"):
        return "pas d'adresse email"
    if not email_valide(p["email"]):
        return "adresse email invalide"
    if supprime:
        return "désinscrit / liste de suppression"
    if p.get("statut") == "repondu":
        return "a répondu"
    if p.get("statut") == "invalide":
        return "adresse en erreur" + (f" ({p['note_statut']})" if p.get("note_statut") else "")
    return ""
