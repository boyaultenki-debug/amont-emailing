"""Emails personnalisés (générés par l'IA) : stockage, validation humaine, branchement sur les campagnes.

Un prospect a au plus UN message courant (email 1 + relance). Une campagne « emails IA »
n'envoie qu'aux prospects dont le message est VALIDÉ. Les mentions légales et le lien de
désinscription restent ajoutés automatiquement au moment de l'envoi (personnalisation.py).
"""
from __future__ import annotations

import json

from .ia import debut
from .outils import iso, maintenant

SALUTATION = "{{salutation}}"
SIGNATURE = "Bien cordialement,\n{{expediteur}}"


def envelopper(corps: str) -> str:
    return f"{SALUTATION}\n\n{corps.strip()}\n\n{SIGNATURE}"


def obtenir(base, mid: int) -> dict:
    m = base.q1("SELECT * FROM messages WHERE id = ?", (mid,))
    if not m:
        raise ValueError("Message introuvable.")
    m["avertissements"] = json.loads(m["avertissements"] or "[]")
    return m


def deja_envoye(base, prospect_id: int) -> bool:
    return base.q1("SELECT 1 FROM envois WHERE prospect_id = ? AND mode = 'reel' AND etape = 1 "
                   "AND statut IN ('envoye', 'en_cours', 'incertain', 'en_attente')", (prospect_id,)) is not None


def enregistrer(base, prospect_id: int, analyse_cle: str, data: dict, avertissements: list, auto_validation=False, quand=None) -> str:
    """Crée ou remplace le message du prospect. Renvoie son statut."""
    now = iso(quand or maintenant())
    if deja_envoye(base, prospect_id):
        raise ValueError("Un premier email a déjà été envoyé à ce prospect : son message n'est plus modifiable.")
    statut = "valide" if (auto_validation and not avertissements) else "en_attente"
    e1, e2 = data["email1"], data["email2"]
    base.ex("""INSERT INTO messages (prospect_id, analyse_cle, objet1, corps1, objet2, corps2, statut, avertissements, modifie, valide_le, cree_le, maj_le)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
               ON CONFLICT (prospect_id) DO UPDATE SET analyse_cle = excluded.analyse_cle, objet1 = excluded.objet1, corps1 = excluded.corps1,
                 objet2 = excluded.objet2, corps2 = excluded.corps2, statut = excluded.statut, avertissements = excluded.avertissements,
                 modifie = 0, valide_le = excluded.valide_le, maj_le = excluded.maj_le""",
            (prospect_id, analyse_cle, e1["objet"], e1["corps"], e2["objet"], e2["corps"], statut,
             json.dumps(avertissements, ensure_ascii=False), now if statut == "valide" else None, now, now))
    return statut


def changer_statut(base, mid: int, statut: str, quand=None) -> dict:
    if statut not in ("valide", "rejete", "en_attente"):
        raise ValueError("Statut inconnu.")
    m = obtenir(base, mid)
    if deja_envoye(base, m["prospect_id"]) and statut != "valide":
        raise ValueError("Ce message a déjà été envoyé.")
    p = base.q1("SELECT email, statut FROM prospects WHERE id = ?", (m["prospect_id"],))
    if statut == "valide":
        if not p or not p["email"]:
            raise ValueError("Ce prospect n'a pas d'adresse email.")
        if base.est_supprime(p["email"]):
            raise ValueError("Cette adresse est dans la liste de suppression : aucun envoi possible.")
    now = iso(quand or maintenant())
    base.ex("UPDATE messages SET statut = ?, valide_le = ?, maj_le = ? WHERE id = ?",
            (statut, now if statut == "valide" else None, now, mid))
    return obtenir(base, mid)


def modifier(base, mid: int, champs: dict, quand=None) -> dict:
    m = obtenir(base, mid)
    if deja_envoye(base, m["prospect_id"]):
        raise ValueError("Ce message a déjà été envoyé : il n'est plus modifiable.")
    maj = {k: str(champs[k]).strip() for k in ("objet1", "corps1", "objet2", "corps2") if k in champs}
    if "objet1" in maj and not maj["objet1"] or "corps1" in maj and not maj["corps1"]:
        raise ValueError("L'objet et le texte de l'email 1 sont obligatoires.")
    for k in ("objet1", "objet2"):
        if k in maj:
            maj[k] = " ".join(maj[k].split())
    if not maj:
        return m
    cols = ", ".join(f"{k} = ?" for k in maj)
    base.ex(f"UPDATE messages SET {cols}, modifie = 1, statut = 'en_attente', valide_le = NULL, maj_le = ? WHERE id = ?",
            (*maj.values(), iso(quand or maintenant()), mid))
    return obtenir(base, mid)


def message_valide(base, prospect_id: int):
    return base.q1("SELECT * FROM messages WHERE prospect_id = ? AND statut = 'valide'", (prospect_id,))


def campagne_pour(c: dict, m: dict) -> dict:
    """Copie de la campagne où les textes sont ceux du message personnalisé du prospect."""
    return {**c, "objet1": m["objet1"], "corps1": envelopper(m["corps1"]),
            "objet2": m["objet2"] or "", "corps2": envelopper(m["corps2"]) if (m["corps2"] or "").strip() else "",
            "message_defaut": ""}


def debuts_recents(base, n: int = 30) -> list:
    return [debut(r["corps1"], 8) for r in base.q("SELECT corps1 FROM messages ORDER BY id DESC LIMIT ?", (n,))]


def lister(base, statut: str = "", recherche_id: int | None = None) -> list:
    sql = """SELECT m.*, p.entreprise, p.email, p.email_confiance, p.email_source, p.site, p.ville, p.metier, p.analyse,
                    p.recherche_id, s.motif AS supprime
               FROM messages m JOIN prospects p ON p.id = m.prospect_id
               LEFT JOIN suppression s ON p.email <> '' AND s.email = p.email WHERE 1 = 1"""
    prm: list = []
    if statut:
        sql += " AND m.statut = ?"
        prm.append(statut)
    if recherche_id:
        sql += " AND p.recherche_id = ?"
        prm.append(recherche_id)
    out = base.q(sql + " ORDER BY m.id DESC", prm)
    for m in out:
        m["avertissements"] = json.loads(m["avertissements"] or "[]")
        m["analyse"] = json.loads(m["analyse"] or "{}")
        m["envoye"] = deja_envoye(base, m["prospect_id"])
    return out
