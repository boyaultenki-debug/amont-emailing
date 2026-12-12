"""Gestion des campagnes : création, ciblage, aperçu, simulation (dry-run), test, programmation."""
from __future__ import annotations

import json
import os
import random
import tempfile
from datetime import datetime, timedelta

from . import dns
from .envoi import ExpediteurSimulation
from .journal import Journal
from .outils import depuis_iso, iso, maintenant, sans_accents
from .personnalisation import rendre, variables_inconnues
from .planificateur import Moteur
from .prospects import raison_exclusion
from .redaction import campagne_pour
from .stockage import Base
from . import desinscription

MODELE = {
    "nom": "",
    "objet1": "Les nouveaux chantiers autour de {{ville}}",
    "corps1": (
        "{{salutation}}\n\n"
        "{{message_perso}}\n\n"
        "Nous lançons un service pour les professionnels du bâtiment en Isère : chaque semaine, vous recevez "
        "par email les nouveaux permis de construire accordés dans un rayon d'environ 30 km autour de {{ville}}, "
        "avec le courrier prêt à envoyer au propriétaire.\n\n"
        "Pour {{entreprise}}, ce sont des projets repérés avant qu'ils aient besoin d'un artisan, "
        "sans démarchage à l'aveugle. Un exemple d'alerte et les tarifs :\n\n"
        "{{lien_landing}}\n\n"
        "Voulez-vous voir un exemple réel près de chez vous ? Il suffit de répondre à cet email.\n\n"
        "Bonne journée,\n{{expediteur}}"
    ),
    "objet2": "Les chantiers autour de {{ville}} : un exemple concret",
    "corps2": (
        "{{salutation}}\n\n"
        "Je reviens vers vous une dernière fois au sujet des nouveaux chantiers autour de {{ville}}. "
        "Si vous le souhaitez, je vous envoie un exemple réel d'alerte de votre secteur, avec le courrier au propriétaire "
        "déjà rédigé : vous jugez sur pièce.\n\n"
        "{{lien_landing}}\n\n"
        "Si ce n'est pas pour vous, aucun souci : c'est mon dernier message.\n\n"
        "Bonne journée,\n{{expediteur}}"
    ),
    "message_defaut": "J'ai trouvé {{entreprise}} en cherchant les professionnels du bâtiment autour de {{ville}}.",
    "delai_relance_jours": 4,
    "filtre": {"metiers": [], "villes": []},
}

# Campagne dont chaque prospect reçoit SON email (généré par l'IA puis validé) : les textes ci-dessous ne servent pas
TEXTE_IA = "(email personnalisé de chaque prospect, généré puis validé dans « Validation »)"
MODELE_IA = {**MODELE, "contenu": "ia", "objet1": TEXTE_IA, "corps1": TEXTE_IA, "objet2": TEXTE_IA, "corps2": TEXTE_IA,
             "message_defaut": "", "filtre": {"metiers": [], "villes": [], "recherches": []}}

MODIFIABLES = ("nom", "objet1", "corps1", "objet2", "corps2", "message_defaut", "delai_relance_jours", "filtre", "contenu")


def _cle(v: str) -> str:
    return sans_accents(v or "").strip().lower()


def obtenir(base, cid: int) -> dict:
    c = base.q1("SELECT * FROM campagnes WHERE id = ?", (cid,))
    if not c:
        raise ValueError("Campagne introuvable.")
    c["filtre"] = json.loads(c["filtre"] or "{}")
    return c


def lister(base) -> list:
    out = base.q("SELECT id, nom, statut, envoi_prevu_le, motif, cree_le FROM campagnes ORDER BY id DESC")
    for c in out:
        c["stats"] = statistiques(base, c["id"])
    return out


def valider(d: dict) -> None:
    if not (d.get("nom") or "").strip():
        raise ValueError("Donnez un nom à la campagne.")
    if d.get("contenu", "modele") not in ("modele", "ia"):
        raise ValueError("Contenu : modèle commun ou emails IA.")
    if d.get("contenu") == "ia":
        for k in ("objet1", "corps1", "objet2", "corps2"):
            d[k] = TEXTE_IA
    if not (d.get("objet1") or "").strip() or not (d.get("corps1") or "").strip():
        raise ValueError("L'objet et le texte de l'email 1 sont obligatoires.")
    if bool((d.get("objet2") or "").strip()) != bool((d.get("corps2") or "").strip()):
        raise ValueError("Relance : remplissez l'objet ET le texte, ou laissez les deux vides.")
    inconnues = variables_inconnues(d.get("objet1"), d.get("corps1"), d.get("objet2"), d.get("corps2"), d.get("message_defaut"))
    if inconnues:
        raise ValueError("Variables inconnues : " + ", ".join("{{" + v + "}}" for v in inconnues))
    try:
        delai = int(d.get("delai_relance_jours", 4))
    except (TypeError, ValueError):
        raise ValueError("Délai de relance invalide.") from None
    if not 1 <= delai <= 30:
        raise ValueError("Le délai de relance doit être compris entre 1 et 30 jours.")


def enregistrer(base, donnees: dict, cid: int | None = None, quand=None) -> int:
    now = iso(quand or maintenant())
    d = {k: donnees[k] for k in MODIFIABLES if k in donnees}
    if cid:
        actuel = obtenir(base, cid)
        if actuel["statut"] != "brouillon":
            raise ValueError("Seule une campagne en brouillon peut être modifiée.")
        d = {**{k: actuel[k] for k in MODIFIABLES}, **d}
    else:
        d = {**(MODELE_IA if d.get("contenu") == "ia" else MODELE), **d}
    valider(d)
    d["nom"] = d["nom"].strip()
    d["delai_relance_jours"] = int(d["delai_relance_jours"])
    f = d.get("filtre") or {}
    d["filtre"] = json.dumps({"metiers": list(f.get("metiers") or []), "villes": list(f.get("villes") or []),
                              "recherches": [int(x) for x in f.get("recherches") or []]}, ensure_ascii=False)
    autre = base.q1("SELECT id FROM campagnes WHERE nom = ? AND id <> ?", (d["nom"], cid or 0))
    if autre:
        raise ValueError("Une campagne porte déjà ce nom.")
    if cid:
        cols = ", ".join(f"{k} = ?" for k in d)
        base.ex(f"UPDATE campagnes SET {cols}, maj_le = ? WHERE id = ?", (*d.values(), now, cid))
        return cid
    cols = ", ".join(d)
    return base.inserer(f"INSERT INTO campagnes ({cols}, cree_le, maj_le) VALUES ({', '.join('?' * len(d))}, ?, ?)",
                        (*d.values(), now, now))


def supprimer(base, cid: int) -> None:
    c = obtenir(base, cid)
    if c["statut"] != "brouillon" or base.q1("SELECT 1 FROM envois WHERE campagne_id = ? AND mode = 'reel'", (cid,)):
        raise ValueError("Seul un brouillon sans envoi réel peut être supprimé (sinon : Annuler).")
    base.ex("DELETE FROM envois WHERE campagne_id = ?", (cid,))
    base.ex("DELETE FROM campagnes WHERE id = ?", (cid,))


# ------------------------------------------------------------------ ciblage
def cibles(base, c: dict) -> list:
    """Prospects visés. Avant programmation : selon le filtre. Après : la liste figée."""
    if c["statut"] != "brouillon":
        return base.q("""SELECT p.*, s.motif AS supprime FROM campagne_prospects cp JOIN prospects p ON p.id = cp.prospect_id
                          LEFT JOIN suppression s ON p.email <> '' AND s.email = p.email
                         WHERE cp.campagne_id = ? ORDER BY p.id""", (c["id"],))
    metiers = {_cle(m) for m in c["filtre"].get("metiers") or []}
    villes = {_cle(v) for v in c["filtre"].get("villes") or []}
    recherches = {int(x) for x in c["filtre"].get("recherches") or []}
    tous = base.q("""SELECT p.*, s.motif AS supprime FROM prospects p
                      LEFT JOIN suppression s ON p.email <> '' AND s.email = p.email ORDER BY p.id""")
    return [p for p in tous if (not metiers or _cle(p["metier"]) in metiers) and (not villes or _cle(p["ville"]) in villes)
            and (not recherches or p.get("recherche_id") in recherches)
            and (c.get("contenu") != "ia" or base.q1("SELECT 1 FROM messages WHERE prospect_id = ?", (p["id"],)))]


def eligibilite(base, cfg, c: dict, now=None):
    now = now or maintenant()
    depuis = iso(now - timedelta(days=cfg.delai_entre_campagnes_jours))
    ok, exclus = [], []
    for p in cibles(base, c):
        raison = raison_exclusion(p, bool(p.get("supprime")))
        if not raison and c.get("contenu") == "ia":
            m = base.q1("SELECT statut FROM messages WHERE prospect_id = ?", (p["id"],))
            if not m:
                raison = "aucun email personnalisé généré"
            elif m["statut"] != "valide":
                raison = "email personnalisé " + ("rejeté" if m["statut"] == "rejete" else "pas encore validé")
        if not raison and base.q1(
                "SELECT 1 FROM envois WHERE prospect_id = ? AND mode = 'reel' AND campagne_id <> ? AND cree_le >= ? "
                "AND statut IN ('envoye', 'en_cours', 'incertain', 'en_attente')", (p["id"], c["id"], depuis)):
            raison = f"déjà contacté par une autre campagne il y a moins de {cfg.delai_entre_campagnes_jours} jours"
        (exclus if raison else ok).append({**p, "raison": raison} if raison else p)
    return ok, exclus


def materialiser(base, c: dict) -> int:
    n = 0
    for p in cibles(base, c):
        n += base.ex("INSERT OR IGNORE INTO campagne_prospects (campagne_id, prospect_id) VALUES (?, ?)", (c["id"], p["id"]))
    return n


# ----------------------------------------------------------------- aperçu
def apercu(base, cfg, cid: int, prospect_id: int, etape: int) -> dict:
    c = obtenir(base, cid)
    p = base.q1("SELECT * FROM prospects WHERE id = ?", (prospect_id,))
    if not p:
        raise ValueError("Prospect introuvable.")
    if c.get("contenu") == "ia":
        m = base.q1("SELECT * FROM messages WHERE prospect_id = ?", (prospect_id,))
        if not m:
            raise ValueError("Aucun email personnalisé pour ce prospect.")
        c = campagne_pour(c, m)
    if etape == 2 and not (c["objet2"] and c["corps2"]):
        raise ValueError("Cette campagne n'a pas de relance.")
    lien = desinscription.lien(cfg, p["email"] or "apercu@example.invalid", p["id"]) if cfg.secret_desinscription \
        else cfg.url_desinscription.rstrip("/") + "/desinscription?t=…"
    r = rendre(cfg, p, c, etape, lien)
    return {"objet": r.objet, "texte": r.texte, "html": r.html, "destinataire": p["email"]}


# ------------------------------------------------------------- simulation
class _JournalNul(Journal):
    def __init__(self):
        super().__init__(None)


def simuler(base, cfg, cid: int, now=None, jours_max: int = 60) -> dict:
    """Dry-run : rejoue toute la campagne sur une COPIE de la base, avec le vrai moteur et une fausse horloge.
    Aucun email n'est envoyé, la vraie base n'est pas modifiée."""
    now = now or maintenant()
    c = obtenir(base, cid)
    if c["statut"] in ("terminee", "annulee"):
        raise ValueError("Cette campagne est terminée.")
    ok, exclus = eligibilite(base, cfg, c, now)
    debut = now
    if c["envoi_prevu_le"] and c["statut"] == "programmee":
        debut = max(now, depuis_iso(c["envoi_prevu_le"]))

    with tempfile.TemporaryDirectory() as dossier:
        chemin = os.path.join(dossier, "simulation.sqlite3")
        base.copier_vers(chemin)
        sb = Base(chemin)
        try:
            sb.ex("UPDATE campagnes SET statut = 'en_pause' WHERE statut IN ('en_cours', 'programmee') AND id <> ?", (cid,))
            if c["statut"] == "brouillon":
                materialiser(sb, c)
            sb.ex("UPDATE campagnes SET statut = 'en_cours' WHERE id = ?", (cid,))
            sb.ex("DELETE FROM etat WHERE cle = 'prochain_envoi_apres'")
            horloge = [debut]
            exp = ExpediteurSimulation()
            m = Moteur(sb, cfg, exp, _JournalNul(), horloge=lambda: horloge[0], alea=random.Random(cid),
                       synchro=lambda now: True)     # simulation : pas d'appel à la page en ligne
            fin = debut + timedelta(days=jours_max)
            premier_id = (sb.q1("SELECT MAX(id) AS n FROM envois") or {}).get("n") or 0
            while horloge[0] < fin:
                m.tick()
                if sb.q1("SELECT statut FROM campagnes WHERE id = ?", (cid,))["statut"] != "en_cours":
                    break
                horloge[0] = m.prochain_reveil(horloge[0])
            lignes = sb.q("""SELECT e.etape, e.envoye_le, e.objet, e.destinataire, p.id AS prospect_id, p.entreprise, p.prenom, p.ville
                               FROM envois e JOIN prospects p ON p.id = e.prospect_id
                              WHERE e.campagne_id = ? AND e.mode = 'reel' AND e.id > ? ORDER BY e.id""", (cid, premier_id))
        finally:
            sb.fermer()

    tz = cfg.tz
    jours_fr = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
    def fr(d):
        d = depuis_iso(d).astimezone(tz)
        return f"{jours_fr[d.weekday()]} {d:%d/%m %H:%M}"
    actions = [{
        "quand": fr(l["envoye_le"]),
        "etape": l["etape"], "entreprise": l["entreprise"], "prenom": l["prenom"], "ville": l["ville"],
        "email": l["destinataire"], "objet": l["objet"], "prospect_id": l["prospect_id"],
    } for l in lignes]
    jours = sorted({l["envoye_le"][:10] for l in lignes})
    return {
        "actions": actions,
        "exclus": [{"entreprise": p["entreprise"], "email": p["email"], "raison": p["raison"]} for p in exclus],
        "resume": {
            "eligibles": len(ok),
            "initiaux": sum(1 for a in actions if a["etape"] == 1),
            "relances": sum(1 for a in actions if a["etape"] == 2),
            "jours_envoi": len(jours),
            "debut": actions[0]["quand"] if actions else None,
            "fin": actions[-1]["quand"] if actions else None,
            "quota_jour": cfg.quota_jour,
            "intervalle": f"{cfg.intervalle_min_s // 60} à {cfg.intervalle_max_s // 60} min",
            "fenetre": f"{cfg.heure_debut} h – {cfg.heure_fin} h" + (", jours ouvrés" if cfg.jours_ouvres else ""),
        },
        "note": "Simulation : aucun email envoyé. Les relances supposent qu'aucun prospect ne répond ni ne se désinscrit.",
    }


# ------------------------------------------------------------------- test
def tester(base, cfg, moteur, cid: int, nb: int = 1) -> list:
    c = obtenir(base, cid)
    ok, _ = eligibilite(base, cfg, c)
    echantillon = ok[:max(1, min(int(nb), 3))]
    if not echantillon:
        echantillon = cibles(base, c)[:1]
    if not echantillon:
        raise ValueError("Aucun prospect dans la cible : impossible de personnaliser un test.")
    return moteur.envoyer_tests(c, echantillon)


# ----------------------------------------------------- envoi réel programmé
def programmer(base, cfg, cid: int, quand_local: str, confirmation: str, verifier=None,
               verifier_domaine=dns.domaine_recoit_mail, now=None) -> dict:
    now = now or maintenant()
    c = obtenir(base, cid)
    if c["statut"] != "brouillon":
        raise ValueError("Seule une campagne en brouillon peut être programmée.")
    if (confirmation or "").strip() != c["nom"]:
        raise ValueError("Confirmation incorrecte : tapez exactement le nom de la campagne.")
    try:
        quand = datetime.fromisoformat(quand_local)
    except (TypeError, ValueError):
        raise ValueError("Date et heure d'envoi invalides.") from None
    quand = (quand.replace(tzinfo=cfg.tz) if quand.tzinfo is None else quand)
    if quand < now - timedelta(minutes=2):
        raise ValueError("La date d'envoi est dans le passé.")
    if quand > now + timedelta(days=60):
        raise ValueError("Date d'envoi trop lointaine (60 jours maximum).")
    problemes = verifier() if verifier else []
    if problemes:
        raise ValueError("Conditions non réunies :\n• " + "\n• ".join(problemes))

    # Domaines des prospects sans serveur mail : adresses en erreur avant même d'envoyer
    ok, _ = eligibilite(base, cfg, c, now)
    sans_mx = []
    vus: dict = {}
    for p in ok:
        domaine = p["email"].rsplit("@", 1)[-1]
        if domaine not in vus:
            vus[domaine] = verifier_domaine(domaine) if verifier_domaine else None
        if vus[domaine] is False:
            base.ex("UPDATE prospects SET statut = 'invalide', note_statut = 'domaine sans serveur mail' WHERE id = ?", (p["id"],))
            sans_mx.append(p["email"])
    if len(ok) - len(sans_mx) <= 0:
        raise ValueError("Aucun prospect éligible dans cette campagne.")

    materialiser(base, c)
    base.ex("UPDATE campagnes SET statut = 'programmee', envoi_prevu_le = ?, confirmee_le = ?, motif = '', maj_le = ? WHERE id = ?",
            (iso(quand), iso(now), iso(now), cid))
    base.evenement(f"Envoi réel programmé le {quand.astimezone(cfg.tz):%d/%m/%Y à %H:%M} "
                   f"({len(ok) - len(sans_mx)} prospects)", "succes", cid, now)
    return {"eligibles": len(ok) - len(sans_mx), "domaines_sans_mx": sans_mx, "envoi_prevu_le": iso(quand)}


def changer(base, cid: int, action: str, confirmation: str = "", verifier=None, now=None) -> dict:
    now = now or maintenant()
    c = obtenir(base, cid)
    s = c["statut"]
    if action == "pause":
        if s not in ("en_cours", "programmee"):
            raise ValueError("Rien à mettre en pause.")
        base.ex("UPDATE campagnes SET statut = 'en_pause', motif = 'Mise en pause', maj_le = ? WHERE id = ?", (iso(now), cid))
        base.evenement("Campagne mise en pause", "info", cid, now)
    elif action == "reprendre":
        if s not in ("en_pause", "interrompue", "arretee"):
            raise ValueError("Cette campagne ne peut pas être reprise.")
        if not c["confirmee_le"]:
            raise ValueError("Cette campagne n'a jamais été confirmée : programmez-la.")
        if (confirmation or "").strip() != c["nom"]:
            raise ValueError("Confirmation incorrecte : tapez exactement le nom de la campagne.")
        problemes = verifier() if verifier else []
        if problemes:
            raise ValueError("Conditions non réunies :\n• " + "\n• ".join(problemes))
        nouveau = "programmee" if c["envoi_prevu_le"] and depuis_iso(c["envoi_prevu_le"]) > now else "en_cours"
        base.ex("UPDATE campagnes SET statut = ?, motif = '', maj_le = ? WHERE id = ?", (nouveau, iso(now), cid))
        base.evenement("Campagne reprise", "succes", cid, now)
    elif action == "annuler":
        if s in ("terminee", "annulee"):
            raise ValueError("Campagne déjà terminée.")
        base.ex("UPDATE campagnes SET statut = 'annulee', motif = 'Annulée', maj_le = ? WHERE id = ?", (iso(now), cid))
        base.evenement("Campagne annulée", "info", cid, now)
    else:
        raise ValueError("Action inconnue.")
    return obtenir(base, cid)


# ------------------------------------------------------------------ suivi
def statistiques(base, cid: int) -> dict:
    lignes = base.q("SELECT etape, statut, COUNT(*) AS n FROM envois WHERE campagne_id = ? AND mode = 'reel' GROUP BY etape, statut", (cid,))
    stats = {"initial": {}, "relance": {}}
    for l in lignes:
        stats["initial" if l["etape"] == 1 else "relance"][l["statut"]] = l["n"]
    stats["cibles"] = base.q1("SELECT COUNT(*) AS n FROM campagne_prospects WHERE campagne_id = ?", (cid,))["n"]
    stats["reponses"] = base.q1("""SELECT COUNT(DISTINCT r.prospect_id) AS n FROM reponses r
                                    JOIN campagne_prospects cp ON cp.prospect_id = r.prospect_id AND cp.campagne_id = ?
                                   WHERE r.type IN ('reponse', 'stop')""", (cid,))["n"]
    stats["tests"] = base.q1("SELECT COUNT(*) AS n FROM envois WHERE campagne_id = ? AND mode = 'test'", (cid,))["n"]
    return stats


def detail(base, cfg, moteur, cid: int) -> dict:
    c = obtenir(base, cid)
    ok, exclus = eligibilite(base, cfg, c)
    envois = base.q("""SELECT e.id, e.etape, e.mode, e.statut, e.destinataire, e.code_erreur, e.erreur, e.envoye_le, e.cree_le,
                              e.tentatives, e.objet, p.entreprise
                         FROM envois e JOIN prospects p ON p.id = e.prospect_id
                        WHERE e.campagne_id = ? ORDER BY e.id DESC LIMIT 300""", (cid,))
    return {
        "campagne": c,
        "stats": statistiques(base, cid),
        "eligibles": [{"id": p["id"], "entreprise": p["entreprise"], "email": p["email"], "prenom": p["prenom"]} for p in ok],
        "exclus": [{"id": p["id"], "entreprise": p["entreprise"], "email": p["email"], "raison": p["raison"]} for p in exclus],
        "reste": moteur.reste(c, maintenant()) if c["statut"] != "brouillon" else None,
        "envois": envois,
    }
