"""Pipeline de prospection automatique : métier + zone + nombre -> emails prêts à valider.

 1. rechercher les entreprises (OpenStreetMap ou Apify)     7. analyser l'entreprise (IA, 1 appel, cache)
 2. supprimer les doublons (base + recherches précédentes)   8. définir l'angle commercial
 3. visiter les sites (robots.txt, 1 requête/s/site)         9. rédiger l'email 1 et la relance
 4. collecter les faits objectifs                           10. enregistrer le tout
 5. trouver les emails publiés                              11. ajouter à une campagne « emails IA » (brouillon)
 6. vérifier les emails (format, domaine, MX, fiabilité)    12. préparer l'envoi : validation humaine, puis
                                                                programmation avec confirmation (inchangé)
Aucun envoi n'a lieu ici. L'IA n'est appelée que pour les entreprises qui ont une adresse fiable.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import traceback

from . import collecte, dns, ia, redaction, sources
from .outils import email_valide, iso, maintenant, normaliser_email, sans_accents
from .web import Navigateur, cle_site, normaliser_url

TYPES = ("tous", "avec_site", "sans_site")
LOT = 8
_en_cours: dict = {}


def normaliser_criteres(d: dict, cfg) -> dict:
    metiers = d.get("metiers") or d.get("metier") or []
    if isinstance(metiers, str):
        metiers = [m for m in re.split(r"[,;\n]", metiers)]
    metiers = [" ".join(m.split()) for m in metiers if m and m.strip()]
    if not metiers:
        raise ValueError("Indiquez au moins un métier.")
    zone = " ".join((d.get("zone") or "").split())
    if not zone:
        raise ValueError("Indiquez une zone (ville, code postal, département ou région).")
    try:
        nombre = int(d.get("nombre") or 20)
    except (TypeError, ValueError):
        raise ValueError("Nombre d'entreprises invalide.") from None
    if not 1 <= nombre <= 200:
        raise ValueError("Nombre d'entreprises : entre 1 et 200 par recherche.")
    type_ = d.get("type") or "tous"
    if type_ not in TYPES:
        raise ValueError("Type : tous, avec_site ou sans_site.")
    offre = (d.get("offre") or cfg.offre_description or "").strip()
    if len(offre) < 30:
        raise ValueError("Décrivez votre offre en une ou deux phrases (OFFRE_DESCRIPTION ou champ « Votre offre ») : "
                         "l'IA en a besoin pour relier ses observations à ce que vous proposez.")
    return {"metiers": metiers, "zone": zone, "nombre": nombre, "type": type_,
            "source": (d.get("source") or cfg.recherche_source or "osm").lower(), "offre": offre,
            "auto_campagne": bool(d.get("auto_campagne"))}


def tel_cle(t: str) -> str:
    chiffres = re.sub(r"\D", "", t or "")
    if chiffres.startswith("33"):
        chiffres = "0" + chiffres[2:]
    return chiffres[-9:] if len(chiffres) >= 9 else ""


def nom_cle(nom: str, ville: str) -> str:
    n = lambda x: " ".join(re.sub(r"[^a-z0-9]+", " ", sans_accents(x or "").lower()).split())   # noqa: E731
    return f"nom:{n(nom)}|{n(ville)}"


def doublon(base, c, site_dom: str) -> str:
    """Raison pour laquelle le candidat est déjà connu, ou chaîne vide."""
    if base.q1("SELECT 1 FROM prospects WHERE cle = ? OR cle = ?", (c.cle, nom_cle(c.nom, c.ville))):
        return "déjà dans la base"
    if site_dom and base.q1("SELECT 1 FROM prospects WHERE site_domaine = ?", (site_dom,)):
        return "même site qu'un prospect existant"
    t = tel_cle(c.telephone)
    if t and any(tel_cle(r["telephone"]) == t for r in base.q("SELECT telephone FROM prospects WHERE telephone LIKE ?", (f"%{t[-4:]}",))):
        return "même téléphone qu'un prospect existant"
    if c.email and base.q1("SELECT 1 FROM prospects WHERE email = ?", (normaliser_email(c.email),)):
        return "même email qu'un prospect existant"
    if base.q1("SELECT 1 FROM prospects WHERE lower(entreprise) = lower(?) AND lower(ville) = lower(?)", (c.nom, c.ville)) and c.ville:
        return "même nom et même ville qu'un prospect existant"
    return ""


class Pipeline:
    def __init__(self, base, cfg, nav=None, source=None, fournisseur=None, verifier_mx=dns.domaine_recoit_mail, journal=None):
        self.base = base
        self.cfg = cfg
        self.nav = nav or Navigateur(cfg, base)
        self.source = source
        self.fournisseur = fournisseur
        self.verifier_mx = verifier_mx
        self.journal = journal or (lambda msg: None)

    # ---------------------------------------------------------- progression
    def _maj(self, rid, prog):
        self.base.ex("UPDATE recherches SET progression = ? WHERE id = ?", (json.dumps(prog, ensure_ascii=False), rid))

    def _annulee(self, rid) -> bool:
        return self.base.etat_get(f"annuler_recherche_{rid}") == "1"

    def creer(self, criteres: dict) -> int:
        return self.base.inserer("INSERT INTO recherches (criteres, cree_le) VALUES (?, ?)",
                                 (json.dumps(criteres, ensure_ascii=False), iso(maintenant())))

    # ------------------------------------------------------------ exécution
    def executer(self, rid: int, criteres: dict) -> dict:
        cfg = self.cfg
        prog = {"etape": "Recherche de la zone", "candidats": 0, "doublons": 0, "fermes": 0, "hors_type": 0, "traites": 0,
                "sites_visites": 0, "sans_email": 0, "emails": 0, "analyses": 0, "depuis_cache": 0, "a_valider": 0,
                "valides_auto": 0, "erreurs_ia": 0, "cout_ia_usd": 0.0, "requetes_web": 0, "journal": []}

        def noter(msg):
            prog["journal"] = (prog["journal"] + [msg])[-60:]
            self.journal(msg)

        try:
            zone = sources.resoudre_zone(self.nav, criteres["zone"])
            prog["zone"] = zone.libelle
            source = self.source or sources.creer_source(criteres["source"], self.nav, cfg)
            fournisseur = self.fournisseur or ia.creer_fournisseur(cfg)
            prog["source"] = source.nom
            prog["modele"] = f"{fournisseur.nom} / {fournisseur.modele}"
            qualifies = 0
            for metier in criteres["metiers"]:
                if qualifies >= criteres["nombre"]:
                    break
                prog["etape"] = f"Recherche « {metier} » ({source.nom})"
                self._maj(rid, prog)
                candidats = source.rechercher(metier, zone, min(criteres["nombre"] * 6, 400))
                prog["candidats"] += len(candidats)
                noter(f"{len(candidats)} entreprise(s) « {metier} » trouvée(s) dans {zone.libelle}")
                retenus = []
                vus = set()
                for c in candidats:
                    if c.ferme:
                        prog["fermes"] += 1
                        continue
                    if (criteres["type"] == "avec_site" and not c.site) or (criteres["type"] == "sans_site" and c.site):
                        prog["hors_type"] += 1
                        continue
                    site_dom = cle_site(normaliser_url(c.site)) if c.site else ""
                    raison = doublon(self.base, c, site_dom) or ("doublon dans les résultats" if (c.cle in vus or (site_dom and site_dom in vus)) else "")
                    if raison:
                        prog["doublons"] += 1
                        continue
                    vus.update({c.cle, site_dom} - {""})
                    retenus.append(c)
                for i in range(0, len(retenus), LOT):
                    if qualifies >= criteres["nombre"] or self._annulee(rid):
                        break
                    lot = retenus[i:i + LOT]
                    prog["etape"] = f"Visite des sites ({prog['traites'] + 1}–{prog['traites'] + len(lot)})"
                    self._maj(rid, prog)
                    collectes = collecte.collecter_plusieurs(self.nav, [c.site for c in lot], self.verifier_mx, cfg.collecte_pages_max)
                    for c, col in zip(lot, collectes):
                        if qualifies >= criteres["nombre"] or self._annulee(rid):
                            break
                        prog["traites"] += 1
                        prog["sites_visites"] += 1 if col.accessible else 0
                        q = self._traiter(rid, criteres, c, col, fournisseur, prog, noter)
                        qualifies += q
                        self._maj(rid, prog)
            prog["requetes_web"] = self.nav.requetes
            statut = "annulee" if self._annulee(rid) else "terminee"
            resultat = {"qualifies": qualifies, "demandes": criteres["nombre"]}
            if criteres.get("auto_campagne") and qualifies:
                resultat["campagne_id"] = self._campagne(rid, criteres, zone.libelle)
                noter("Campagne « emails IA » créée en brouillon : rien ne part sans validation ni confirmation.")
            if qualifies < criteres["nombre"] and statut == "terminee":
                noter(f"Seulement {qualifies} entreprise(s) avec une adresse fiable sur {criteres['nombre']} demandées "
                      "(élargissez la zone ou ajoutez un métier).")
            prog["etape"] = "Terminé" if statut == "terminee" else "Annulé"
            self._maj(rid, prog)
            self.base.ex("UPDATE recherches SET statut = ?, resultat = ?, campagne_id = ?, fini_le = ? WHERE id = ?",
                         (statut, json.dumps(resultat), resultat.get("campagne_id"), iso(maintenant()), rid))
            self.base.evenement(f"Prospection #{rid} : {qualifies} email(s) généré(s) ({', '.join(criteres['metiers'])} · {prog.get('zone')})",
                                "succes" if qualifies else "info")
            return {"id": rid, "statut": statut, "progression": prog, **resultat}
        except Exception as e:      # noqa: BLE001
            traceback.print_exc()
            prog["etape"] = "Erreur"
            self._maj(rid, prog)
            self.base.ex("UPDATE recherches SET statut = 'erreur', erreur = ?, fini_le = ? WHERE id = ?", (str(e)[:500], iso(maintenant()), rid))
            raise

    def _traiter(self, rid, criteres, c, col, fournisseur, prog, noter) -> int:
        """Une entreprise : enregistrement, choix de l'email, analyse IA, message. Renvoie 1 si qualifiée."""
        base, cfg = self.base, self.cfg
        now = iso(maintenant())
        faits = col.faits()
        site_final = (faits.get("site") or {}).get("url") or normaliser_url(c.site)
        site_dom = cle_site(site_final) if site_final else ""
        description = c.description or ((faits.get("site") or {}).get("meta_description") or "")
        fiche = {k: v for k, v in {"nom": c.nom, "metier": c.metier, "ville": c.ville, "categorie": c.categorie,
                                   "description_publique": c.description, "note_google": c.note, "nombre_avis_google": c.nb_avis,
                                   "source": c.source}.items() if v not in (None, "")}
        pid = base.inserer(
            """INSERT INTO prospects (cle, entreprise, ville, metier, type, site, source, telephone, adresse, page_contact,
                                      description, site_domaine, faits, recherche_id, etape_pipeline, cree_le, maj_le)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'trouvee', ?, ?)""",
            (c.cle, c.nom, c.ville, c.metier, c.categorie, site_final or "", c.source, c.telephone,
             " ".join(x for x in (c.adresse, c.code_postal) if x), col.page_contact, description[:300], site_dom,
             json.dumps({"fiche": fiche, "faits": faits}, ensure_ascii=False), rid, now, now))

        # Emails : ceux du site + celui publié par la source. Rien n'est deviné.
        proposes = list(col.emails)
        if c.email:
            score, notes = collecte.evaluer_email(c.email, site_dom.split(":")[0], "OpenStreetMap", "", self.verifier_mx)
            if score:
                proposes.append({"email": normaliser_email(c.email), "source": c.source, "confiance": score, "notes": "; ".join(notes)})
        proposes.sort(key=lambda x: -x["confiance"])
        for e in proposes:
            base.ex("INSERT OR IGNORE INTO emails_trouves (prospect_id, email, source, confiance, notes, cree_le) VALUES (?, ?, ?, ?, ?, ?)",
                    (pid, e["email"], e["source"], e["confiance"], e["notes"], now))
        choisi, raison = None, "aucune adresse publiée"
        for e in proposes:
            if e["confiance"] < cfg.email_confiance_min:
                raison = f"adresse peu fiable ({e['email']}, {e['confiance']}/100)"
                continue
            if not email_valide(e["email"]):
                continue
            if base.est_supprime(e["email"]):
                raison = f"{e['email']} est dans la liste de suppression (opposition)"
                continue
            if base.q1("SELECT 1 FROM prospects WHERE email = ? AND id <> ?", (e["email"], pid)):
                raison = f"{e['email']} appartient déjà à un autre prospect"
                continue
            choisi = e
            break
        if not choisi:
            base.ex("UPDATE prospects SET etape_pipeline = 'sans_email', note_statut = ? WHERE id = ?", (raison, pid))
            prog["sans_email"] += 1
            noter(f"{c.nom} : pas d'adresse fiable ({raison}) → entreprise suivante")
            return 0
        base.ex("UPDATE prospects SET email = ?, email_source = ?, email_confiance = ?, etape_pipeline = 'email_trouve' WHERE id = ?",
                (choisi["email"], choisi["source"], choisi["confiance"], pid))
        base.ex("UPDATE emails_trouves SET retenu = 1 WHERE prospect_id = ? AND email = ?", (pid, choisi["email"]))
        prog["emails"] += 1

        if prog["cout_ia_usd"] >= cfg.ia_budget_usd:
            noter(f"{c.nom} : budget IA atteint ({cfg.ia_budget_usd} $), analyse non faite")
            return 0
        try:
            res = ia.analyser(base, fournisseur, criteres["offre"], fiche, faits, redaction.debuts_recents(base), pid)
        except ia.IAErreur as e:
            prog["erreurs_ia"] += 1
            base.ex("UPDATE prospects SET note_statut = ? WHERE id = ?", (f"IA : {e}", pid))
            noter(f"{c.nom} : analyse IA impossible ({e})")
            if prog["erreurs_ia"] >= 3 and prog["analyses"] == 0:
                raise ia.IAErreur(f"L'IA ne répond pas correctement : {e}") from None
            return 0
        prog["analyses"] += 1
        prog["depuis_cache"] += 1 if res["depuis_cache"] else 0
        prog["cout_ia_usd"] = round(prog["cout_ia_usd"] + res["cout_usd"], 6)
        d = res["donnees"]
        statut = enregistrer_analyse(base, cfg, pid, res)
        prog["valides_auto" if statut == "valide" else "a_valider"] += 1
        noter(f"{c.nom} : email généré ({ia.LIBELLES_ANGLE.get(d['angle']['type'], '')}"
              + (f", {len(res['avertissements'])} point(s) à vérifier" if res["avertissements"] else "") + ")")
        return 1

    def _campagne(self, rid, criteres, zone) -> int:
        from . import campagne
        nom = f"IA · {', '.join(criteres['metiers'])} · {zone} · #{rid}"
        return campagne.enregistrer(self.base, {**campagne.MODELE_IA, "nom": nom[:120], "filtre": {"recherches": [rid]}})


def enregistrer_analyse(base, cfg, pid: int, res: dict) -> str:
    d = res["donnees"]
    analyse = {k: d.get(k) for k in ("activite", "prestations", "positionnement", "presence_en_ligne", "qualite_site", "observations", "angle")}
    base.ex("UPDATE prospects SET analyse = ?, etape_pipeline = 'analyse' WHERE id = ?", (json.dumps(analyse, ensure_ascii=False), pid))
    statut = redaction.enregistrer(base, pid, res["cle"], d, res["avertissements"], cfg.auto_validation)
    base.ex("UPDATE prospects SET etape_pipeline = ? WHERE id = ?", ("valide" if statut == "valide" else "a_valider", pid))
    return statut


def regenerer(base, cfg, prospect_id: int, offre: str = "", fournisseur=None) -> dict:
    """Nouvelle rédaction pour un prospect (nouvel appel IA, le cache est ignoré). Message remis « à valider »."""
    p = base.q1("SELECT * FROM prospects WHERE id = ?", (prospect_id,))
    if not p or not p["faits"]:
        raise ValueError("Ce prospect ne vient pas de la prospection automatique (aucun fait relevé).")
    if redaction.deja_envoye(base, prospect_id):
        raise ValueError("Un premier email a déjà été envoyé à ce prospect.")
    if not p["email"]:
        raise ValueError("Ce prospect n'a pas d'adresse fiable.")
    stock = json.loads(p["faits"])
    offre = (offre or "").strip()
    if not offre and p["recherche_id"]:
        r = base.q1("SELECT criteres FROM recherches WHERE id = ?", (p["recherche_id"],))
        offre = json.loads(r["criteres"]).get("offre", "") if r else ""
    offre = offre or cfg.offre_description
    if len(offre.strip()) < 30:
        raise ValueError("Décrivez votre offre (OFFRE_DESCRIPTION).")
    f = fournisseur or ia.creer_fournisseur(cfg)
    res = ia.analyser(base, f, offre, stock["fiche"], stock["faits"], redaction.debuts_recents(base), prospect_id, forcer=True)
    statut = enregistrer_analyse(base, cfg, prospect_id, res)
    return {"statut": statut, "avertissements": res["avertissements"], "cout_usd": res["cout_usd"]}


# ------------------------------------------------------------ en arrière-plan
def demarrer(base, cfg, donnees: dict, **kwargs) -> int:
    """Lance une recherche dans un fil séparé (interface web). Renvoie son identifiant."""
    criteres = normaliser_criteres(donnees, cfg)
    if any(t.is_alive() for t in _en_cours.values()):
        raise ValueError("Une prospection est déjà en cours : attendez qu'elle se termine (ou annulez-la).")
    p = Pipeline(base, cfg, **kwargs)
    if p.fournisseur is None:
        p.fournisseur = ia.creer_fournisseur(cfg)       # erreur de configuration IA signalée tout de suite
    rid = p.creer(criteres)

    def tourner():
        try:
            p.executer(rid, criteres)
        except Exception as e:      # noqa: BLE001
            base.evenement(f"Prospection #{rid} interrompue : {e}", "erreur")

    t = threading.Thread(target=tourner, daemon=True)
    _en_cours[rid] = t
    t.start()
    return rid


def annuler(base, rid: int) -> None:
    base.etat_set(f"annuler_recherche_{rid}", "1")


def au_demarrage(base) -> None:
    base.ex("UPDATE recherches SET statut = 'interrompue', fini_le = ? WHERE statut = 'en_cours'", (iso(maintenant()),))


def lister(base) -> list:
    out = base.q("SELECT * FROM recherches ORDER BY id DESC LIMIT 50")
    for r in out:
        for k in ("criteres", "progression", "resultat"):
            r[k] = json.loads(r[k] or "{}")
    return out


# ---------------------------------------------------------------- dry-run
def simuler(base, cfg, donnees: dict, nav=None, source=None, verifier_mx=dns.domaine_recoit_mail) -> dict:
    """Dry-run : tout le pipeline sur une COPIE de la base, avec une IA factice (aucun coût).
    Les sites publics sont réellement visités (lecture seule) ; rien n'est enregistré ; rien n'est envoyé."""
    criteres = normaliser_criteres(donnees, cfg)
    criteres["auto_campagne"] = False
    if source is None and criteres["source"] != "osm":
        raise ValueError("Le dry-run n'utilise que la source gratuite OpenStreetMap (--source osm) : "
                         f"Apify coûterait environ {round(min(criteres['nombre'] * 6, 400) * sources.APIFY_PRIX_LIEU, 2)} $.")
    with tempfile.TemporaryDirectory() as dossier:
        from .stockage import Base
        chemin = os.path.join(dossier, "dry-run.sqlite3")
        base.copier_vers(chemin)
        sb = Base(chemin)
        try:
            p = Pipeline(sb, cfg, nav=nav or Navigateur(cfg, None), source=source,
                         fournisseur=ia.FournisseurFactice(), verifier_mx=verifier_mx)
            rid = p.creer(criteres)
            res = p.executer(rid, criteres)
            lignes = sb.q("""SELECT p.entreprise, p.ville, p.site, p.email, p.email_source, p.email_confiance, p.etape_pipeline,
                                    p.note_statut, m.objet1 FROM prospects p LEFT JOIN messages m ON m.prospect_id = p.id
                              WHERE p.recherche_id = ? ORDER BY p.id""", (rid,))
        finally:
            sb.fermer()
    modele = cfg.ia_modele if cfg.ia_fournisseur == "anthropic" else f"{cfg.ia_fournisseur}:{cfg.ia_modele}"
    return {
        "progression": res["progression"], "qualifies": res["qualifies"], "entreprises": lignes,
        "estimation_ia": {"modele": modele, "analyses": res["progression"]["emails"],
                          "cout_usd": ia.estimer(cfg.ia_modele, res["progression"]["emails"]) if cfg.ia_fournisseur == "anthropic" else 0.0},
        "estimation_apify_usd": round(min(criteres["nombre"] * 6, 400) * sources.APIFY_PRIX_LIEU, 2),
        "note": "Dry-run : aucune donnée enregistrée, aucune IA payante appelée, aucun email envoyé.",
    }
