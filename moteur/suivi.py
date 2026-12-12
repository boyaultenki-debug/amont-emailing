"""Tableau de suivi de la prospection : une ligne par entreprise, statut calculé à partir des données réelles."""
from __future__ import annotations

import json

STATUTS = [
    ("trouvee", "Entreprise trouvée"), ("email_trouve", "Email trouvé"), ("analyse", "Analyse terminée"),
    ("genere", "Email généré"), ("a_valider", "En attente de validation"), ("envoye", "Envoyé"),
    ("repondu", "Répondu"), ("a_relancer", "À relancer"), ("desinscrit", "Désinscrit"), ("invalide", "Adresse invalide"),
]
LIBELLES = dict(STATUTS)

SQL = """SELECT p.*, m.id AS message_id, m.statut AS msg_statut, m.objet1 AS msg_objet, m.corps2 AS msg_corps2,
       s.motif AS supp_motif,
       (SELECT MIN(e.envoye_le) FROM envois e WHERE e.prospect_id = p.id AND e.mode = 'reel' AND e.etape = 1 AND e.statut = 'envoye') AS premier_contact,
       (SELECT e.statut FROM envois e WHERE e.prospect_id = p.id AND e.mode = 'reel' AND e.etape = 1 ORDER BY e.id DESC LIMIT 1) AS envoi1,
       (SELECT e.statut FROM envois e WHERE e.prospect_id = p.id AND e.mode = 'reel' AND e.etape = 2 ORDER BY e.id DESC LIMIT 1) AS envoi2,
       (SELECT e.envoye_le FROM envois e WHERE e.prospect_id = p.id AND e.mode = 'reel' AND e.etape = 2 AND e.statut = 'envoye' LIMIT 1) AS relance_le,
       (SELECT r.type FROM reponses r WHERE r.prospect_id = p.id AND r.type IN ('reponse', 'stop') ORDER BY r.id DESC LIMIT 1) AS reponse,
       (SELECT r.recu_le FROM reponses r WHERE r.prospect_id = p.id AND r.type IN ('reponse', 'stop') ORDER BY r.id DESC LIMIT 1) AS reponse_le
  FROM prospects p
  LEFT JOIN messages m ON m.prospect_id = p.id
  LEFT JOIN suppression s ON p.email <> '' AND s.email = p.email"""

ENVOI = {"envoye": "Envoyé", "echoue": "Échec", "en_attente": "Nouvel essai prévu", "en_cours": "En cours", "incertain": "Incertain"}


def statut(r: dict) -> str:
    if r["supp_motif"] in ("desinscription", "reponse_stop", "manuel") or r["reponse"] == "stop":
        return "desinscrit"
    if r["statut"] == "invalide" or r["supp_motif"] == "invalide":
        return "invalide"
    if r["statut"] == "repondu" or r["reponse"] == "reponse":
        return "repondu"
    if r["envoi1"] == "envoye":
        if r["envoi2"] is None and (r["msg_corps2"] or r["message_id"] is None):
            return "a_relancer"
        return "envoye"
    if r["msg_statut"] == "valide":
        return "genere"
    if r["msg_statut"] == "en_attente":
        return "a_valider"
    if r["analyse"]:
        return "analyse"
    if r["email"]:
        return "email_trouve"
    return "trouvee"


def ligne(r: dict) -> dict:
    a = json.loads(r["analyse"] or "{}")
    st = statut(r)
    if r["reponse"] == "reponse" or r["statut"] == "repondu":
        rep = "Répondu"
    elif r["reponse"] == "stop" or st == "desinscrit":
        rep = "Désinscrit"
    else:
        rep = "—" if not r["premier_contact"] else "Pas de réponse"
    if r["envoi2"]:
        relance = ENVOI.get(r["envoi2"], r["envoi2"])
    elif st in ("repondu", "desinscrit", "invalide") and r["premier_contact"]:
        relance = "Annulée"
    elif st == "a_relancer":
        relance = "Prévue"
    else:
        relance = "—"
    return {
        "id": r["id"], "entreprise": r["entreprise"], "secteur": r["metier"] or r["type"], "ville": r["ville"],
        "site": r["site"], "email": r["email"], "source": r["email_source"], "fiabilite": r["email_confiance"],
        "analyse": " · ".join(x for x in (a.get("activite"), a.get("qualite_site")) if x),
        "opportunite": (a.get("angle") or {}).get("resume", ""),
        "email_genere": r["msg_objet"] or "", "message_id": r["message_id"], "message_statut": r["msg_statut"],
        "statut_envoi": ENVOI.get(r["envoi1"], "—") if r["envoi1"] else "—",
        "premier_contact": r["premier_contact"], "statut_reponse": rep, "statut_relance": relance,
        "statut": st, "statut_libelle": LIBELLES[st], "note": r["note_statut"], "recherche_id": r["recherche_id"],
    }


def tableau(base, statut_filtre: str = "", recherche_id: int | None = None) -> dict:
    sql, prm = SQL, []
    if recherche_id:
        sql += " WHERE p.recherche_id = ?"
        prm.append(recherche_id)
    lignes = [ligne(r) for r in base.q(sql + " ORDER BY p.id DESC", prm)]
    compteurs = {k: 0 for k, _ in STATUTS}
    for l in lignes:
        compteurs[l["statut"]] += 1
    if statut_filtre:
        lignes = [l for l in lignes if l["statut"] == statut_filtre]
    return {"lignes": lignes, "compteurs": compteurs, "statuts": STATUTS}
