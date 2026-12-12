"""Moteur d'envoi : décide quoi envoyer, quand, et s'arrête tout seul si quelque chose cloche.

Il avance par « ticks » (toutes les 5 s dans l'application). À chaque tick, au plus UN email part,
et seulement si :
  - une campagne est « en cours » ;
  - la pause aléatoire (2 à 4 min) depuis le dernier envoi est écoulée ;
  - on est dans la plage horaire d'envoi ;
  - le quota du jour n'est pas atteint.

Tout l'état est en base : après un redémarrage, le moteur reprend exactement où il en était.
"""
from __future__ import annotations

import random
import sqlite3
import threading
import traceback
from collections import namedtuple
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from . import desinscription, synchro
from .composition import construire
from .envoi import Resultat
from .outils import depuis_iso, email_valide, iso, normaliser_email
from .personnalisation import rendre
from .redaction import campagne_pour, message_valide

Action = namedtuple("Action", "campagne prospect etape envoi_id en_reponse_a")

ELIGIBLE = """p.statut = 'actif' AND p.email <> ''
  AND NOT EXISTS (SELECT 1 FROM suppression s WHERE s.email = p.email)"""

# Pas deux séquences en parallèle (ni trop rapprochées) pour la même personne
PAS_CONTACTE_AILLEURS = """NOT EXISTS (SELECT 1 FROM envois x WHERE x.prospect_id = p.id AND x.mode = 'reel'
  AND x.campagne_id <> :cid AND x.statut IN ('envoye', 'en_cours', 'incertain', 'en_attente') AND x.cree_le >= :depuis)"""

# Campagne « emails IA » : uniquement les prospects dont le message personnalisé est VALIDÉ
MESSAGE_VALIDE = """(:ia = 0 OR EXISTS (SELECT 1 FROM messages m WHERE m.prospect_id = p.id AND m.statut = 'valide'))"""
RELANCE_VALIDEE = """(:ia = 0 OR EXISTS (SELECT 1 FROM messages m WHERE m.prospect_id = p.id AND m.statut = 'valide' AND m.corps2 <> ''))"""

SQL_INITIAL = f"""SELECT p.* FROM campagne_prospects cp JOIN prospects p ON p.id = cp.prospect_id
 WHERE cp.campagne_id = :cid AND {ELIGIBLE} AND {MESSAGE_VALIDE}
   AND NOT EXISTS (SELECT 1 FROM envois e WHERE e.campagne_id = :cid AND e.prospect_id = p.id
                     AND e.etape = 1 AND e.mode = 'reel')
   AND {PAS_CONTACTE_AILLEURS}"""

SQL_RELANCE = f"""SELECT p.*, e.message_id AS mid1, e.envoye_le AS envoye1 FROM envois e
  JOIN prospects p ON p.id = e.prospect_id
 WHERE e.campagne_id = :cid AND e.mode = 'reel' AND e.etape = 1 AND e.statut = 'envoye'
   AND {ELIGIBLE} AND {RELANCE_VALIDEE}
   AND NOT EXISTS (SELECT 1 FROM envois e2 WHERE e2.campagne_id = e.campagne_id AND e2.prospect_id = p.id
                     AND e2.etape = 2 AND e2.mode = 'reel')
   AND NOT EXISTS (SELECT 1 FROM reponses r WHERE r.prospect_id = p.id AND r.type IN ('reponse', 'stop'))"""

SQL_REPRISE = """SELECT e.id AS envoi_id, e.etape AS etape_envoi, e.prochaine_tentative, p.* FROM envois e
  JOIN prospects p ON p.id = e.prospect_id
 WHERE e.campagne_id = :cid AND e.mode = 'reel' AND e.statut = 'en_attente'"""


def a_relance(c: dict) -> bool:
    return bool((c.get("objet2") or "").strip() and (c.get("corps2") or "").strip())


class Moteur:
    def __init__(self, base, cfg, expediteur, journal, horloge=None, alea=None, verifier=None, boite=None, synchro=None):
        self.base = base
        self.cfg = cfg
        self.expediteur = expediteur
        self.journal = journal
        self.horloge = horloge or (lambda: datetime.now(timezone.utc))
        self.alea = alea or random.SystemRandom()
        self.verifier = verifier        # () -> liste de problèmes bloquants (avant lancement réel)
        self.boite = boite              # (now) -> dict : relève les réponses
        self.synchro = synchro          # (now) -> bool : liste des désinscriptions en ligne à jour (défaut : synchro.a_jour)
        self._verrou = threading.RLock()
        self._derniere_releve = None

    # ------------------------------------------------------------------ temps
    def dans_fenetre(self, now) -> bool:
        l = now.astimezone(self.cfg.tz)
        if self.cfg.jours_ouvres and l.weekday() >= 5:
            return False
        return self.cfg.heure_debut <= l.hour < self.cfg.heure_fin

    def prochaine_ouverture(self, now):
        tz = self.cfg.tz
        l = now.astimezone(tz)
        for i in range(0, 10):
            j = (l + timedelta(days=i)).date()
            debut = datetime(j.year, j.month, j.day, self.cfg.heure_debut, tzinfo=tz)
            fin = datetime(j.year, j.month, j.day, self.cfg.heure_fin, tzinfo=tz)
            if self.cfg.jours_ouvres and debut.weekday() >= 5:
                continue
            if l < fin:
                return max(debut, l).astimezone(timezone.utc)
        return now + timedelta(days=1)

    def debut_jour(self, now):
        l = now.astimezone(self.cfg.tz)
        return datetime(l.year, l.month, l.day, tzinfo=self.cfg.tz)

    def envois_du_jour(self, now) -> int:
        debut = self.debut_jour(now)
        r = self.base.q1("SELECT COUNT(*) AS n FROM tentatives WHERE quand >= ? AND quand < ? AND resultat <> 'rebond'",
                         (iso(debut), iso(debut + timedelta(days=1))))
        return r["n"]

    def quota_restant(self, now) -> int:
        return max(0, self.cfg.quota_jour - self.envois_du_jour(now))

    def _params(self, c, now) -> dict:
        return {"cid": c["id"], "depuis": iso(now - timedelta(days=self.cfg.delai_entre_campagnes_jours)),
                "ia": 1 if c.get("contenu") == "ia" else 0}

    # ------------------------------------------------------------- sélection
    def prochaine_action(self, c, now):
        prm = self._params(c, now)
        r = self.base.q1(SQL_REPRISE + " AND (e.prochaine_tentative IS NULL OR e.prochaine_tentative <= :n) ORDER BY e.id LIMIT 1",
                         {**prm, "n": iso(now)})
        if r:
            mid1 = ""
            if r["etape_envoi"] == 2:
                e1 = self.base.q1("SELECT message_id FROM envois WHERE campagne_id = ? AND prospect_id = ? AND etape = 1 AND mode = 'reel'",
                                  (c["id"], r["id"]))
                mid1 = e1["message_id"] if e1 else ""
            return Action(c, r, r["etape_envoi"], r["envoi_id"], mid1)
        if a_relance(c):
            limite = iso(now - timedelta(days=c["delai_relance_jours"]))
            r = self.base.q1(SQL_RELANCE + " AND e.envoye_le <= :limite ORDER BY e.envoye_le LIMIT 1", {**prm, "limite": limite})
            if r:
                return Action(c, r, 2, None, r["mid1"])
        r = self.base.q1(SQL_INITIAL + " ORDER BY p.id LIMIT 1", prm)
        if r:
            return Action(c, r, 1, None, "")
        return None

    def reste(self, c, now) -> dict:
        prm = self._params(c, now)
        compter = lambda sql: self.base.q1(f"SELECT COUNT(*) AS n FROM ({sql})", prm)["n"]   # noqa: E731
        return {
            "initiaux": compter(SQL_INITIAL),
            "relances": compter(SQL_RELANCE) if a_relance(c) else 0,
            "reprises": compter(SQL_REPRISE),
        }

    def prochaine_echeance(self, c):
        """Date du prochain envoi qui deviendra dû (relance ou nouvelle tentative), ou None."""
        prm = self._params(c, self.horloge())
        dates = []
        if a_relance(c):
            r = self.base.q1(f"SELECT MIN(envoye1) AS d FROM ({SQL_RELANCE})", prm)
            if r and r["d"]:
                dates.append(depuis_iso(r["d"]) + timedelta(days=c["delai_relance_jours"]))
        r = self.base.q1(f"SELECT MIN(prochaine_tentative) AS d FROM ({SQL_REPRISE})", prm)
        if r and r["d"]:
            dates.append(depuis_iso(r["d"]))
        return min(dates) if dates else None

    # ------------------------------------------------------------- message
    def message(self, c, p, etape, destinataire, lien, en_reponse_a="", prefixe="", test=False):
        if c.get("contenu") == "ia":
            m = message_valide(self.base, p["id"])
            if not m and test:      # en mode test (vers soi-même), un message pas encore validé peut être essayé
                m = self.base.q1("SELECT * FROM messages WHERE prospect_id = ? AND statut <> 'rejete'", (p["id"],))
            if not m:
                raise ValueError(f"Aucun email personnalisé validé pour {p['entreprise']}.")
            c = campagne_pour(c, m)
        rendu = rendre(self.cfg, p, c, etape, lien)
        if prefixe:
            rendu = replace(rendu, objet=prefixe + rendu.objet)
        return construire(self.cfg, rendu, destinataire, lien, en_reponse_a)

    # ------------------------------------------------------------- exécution
    def executer(self, a: Action, now):
        c, p, etape = a.campagne, a.prospect, a.etape
        try:
            with self.base.tx() as cx:
                # Dernière vérification, juste avant l'envoi
                actuel = cx.execute("SELECT statut, email FROM prospects WHERE id = ?", (p["id"],)).fetchone()
                supprime = cx.execute("SELECT 1 FROM suppression WHERE email = ?", (p["email"],)).fetchone()
                camp = cx.execute("SELECT statut FROM campagnes WHERE id = ?", (c["id"],)).fetchone()
                exclu = (supprime or not actuel or actuel["statut"] != "actif" or actuel["email"] != p["email"]
                         or not email_valide(p["email"]))
                if c.get("contenu") == "ia" and not cx.execute(
                        "SELECT 1 FROM messages WHERE prospect_id = ? AND statut = 'valide'", (p["id"],)).fetchone():
                    exclu = True        # message dévalidé ou rejeté entre-temps
                if camp["statut"] != "en_cours":
                    return {"statut": "exclu"}
                if exclu:
                    if a.envoi_id:
                        cx.execute("UPDATE envois SET statut = 'echoue', code_erreur = 'EXCLU', erreur = 'exclu avant renvoi' WHERE id = ?",
                                   (a.envoi_id,))
                    if actuel and not email_valide(p["email"]):
                        cx.execute("UPDATE prospects SET statut = 'invalide', note_statut = 'syntaxe' WHERE id = ?", (p["id"],))
                    return {"statut": "exclu"}
                if a.envoi_id:
                    cur = cx.execute("UPDATE envois SET statut = 'en_cours', tentatives = tentatives + 1 WHERE id = ? AND statut = 'en_attente'",
                                     (a.envoi_id,))
                    if cur.rowcount == 0:
                        return {"statut": "doublon"}
                    envoi_id = a.envoi_id
                else:
                    envoi_id = cx.execute(
                        "INSERT INTO envois (campagne_id, prospect_id, etape, mode, destinataire, statut, tentatives, cree_le) "
                        "VALUES (?, ?, ?, 'reel', ?, 'en_cours', 1, ?)",
                        (c["id"], p["id"], etape, p["email"], iso(now))).lastrowid
        except sqlite3.IntegrityError:
            return {"statut": "doublon"}      # déjà réservé : jamais deux fois

        try:
            lien = desinscription.lien(self.cfg, p["email"], p["id"])
            msg = self.message(c, p, etape, p["email"], lien, a.en_reponse_a)
            self.base.ex("UPDATE envois SET objet = ? WHERE id = ?", (msg["Subject"], envoi_id))
        except Exception as e:      # noqa: BLE001
            self.base.ex("UPDATE envois SET statut = 'echoue', code_erreur = 'RENDU', erreur = ? WHERE id = ?", (str(e)[:300], envoi_id))
            self.base.evenement(f"Impossible de composer l'email pour {p['entreprise']} : {e}", "erreur", c["id"])
            return {"statut": "echoue", "resultat": Resultat("fatal", "RENDU", str(e)), "envoi_id": envoi_id}

        r = self.expediteur.envoyer(msg, p["email"])
        statut = self.enregistrer(envoi_id, c, p, etape, "reel", r, now)
        return {"statut": statut, "resultat": r, "envoi_id": envoi_id}

    def enregistrer(self, envoi_id, c, p, etape, mode, r: Resultat, now) -> str:
        cat = r.categorie
        with self.base.tx() as cx:
            t = cx.execute("SELECT tentatives FROM envois WHERE id = ?", (envoi_id,)).fetchone()[0]
            if cat == "ok":
                cx.execute("UPDATE envois SET statut = 'envoye', message_id = ?, envoye_le = ?, code_erreur = '', erreur = '' WHERE id = ?",
                           (r.message_id, iso(now), envoi_id))
                statut = "envoye"
            elif cat == "invalide":
                cx.execute("UPDATE envois SET statut = 'echoue', code_erreur = ?, erreur = ? WHERE id = ?", (r.code, r.detail, envoi_id))
                if mode == "reel":
                    cx.execute("UPDATE prospects SET statut = 'invalide', note_statut = ?, maj_le = ? WHERE id = ?",
                               (f"SMTP {r.code}", iso(now), p["id"]))
                    cx.execute("INSERT OR IGNORE INTO suppression (email, motif, source, cree_le) VALUES (?, 'invalide', ?, ?)",
                               (p["email"], f"SMTP {r.code}", iso(now)))
                statut = "echoue"
            else:   # temporaire, bloque, fatal
                if cat != "temporaire":     # pas la faute du destinataire : ne consomme pas ses essais
                    t = max(t - 1, 0)
                    cx.execute("UPDATE envois SET tentatives = ? WHERE id = ?", (t, envoi_id))
                if mode == "reel" and (cat != "temporaire" or t < self.cfg.max_tentatives):
                    attente = timedelta(minutes=15 * max(t, 1)) if cat == "temporaire" else timedelta(0)
                    cx.execute("UPDATE envois SET statut = 'en_attente', prochaine_tentative = ?, code_erreur = ?, erreur = ? WHERE id = ?",
                               (iso(now + attente), r.code, r.detail, envoi_id))
                    statut = "en_attente"
                else:
                    cx.execute("UPDATE envois SET statut = 'echoue', code_erreur = ?, erreur = ? WHERE id = ?", (r.code, r.detail, envoi_id))
                    statut = "echoue"
            cx.execute("INSERT INTO tentatives (envoi_id, campagne_id, mode, quand, resultat, code) VALUES (?, ?, ?, ?, ?, ?)",
                       (envoi_id, c["id"], mode, iso(now), cat, r.code))
        dest = self.base.q1("SELECT destinataire FROM envois WHERE id = ?", (envoi_id,))["destinataire"]
        self.journal.ecrire(prospect=p, email=dest, quand=now, etape=etape, statut=statut, code=r.code,
                            message_id=r.message_id, campagne=c["nom"], mode=mode)
        if statut != "envoye":
            self.base.evenement(f"{'Test' if mode == 'test' else p['entreprise']} : {r.code} {r.detail}".strip(),
                                "erreur" if statut == "echoue" else "alerte", c["id"], now)
        return statut

    # --------------------------------------------------------- coupe-circuit
    def arreter(self, ids, motif, now) -> None:
        for cid in ids:
            n = self.base.ex("UPDATE campagnes SET statut = 'arretee', motif = ?, maj_le = ? WHERE id = ? AND statut IN ('en_cours', 'programmee')",
                             (motif, iso(now), cid))
            if n:
                self.base.evenement(f"Campagne arrêtée : {motif}", "alerte", cid, now)

    def coupe_circuit(self, c, r: Resultat, now):
        cfg = self.cfg
        toutes = [x["id"] for x in self.base.q("SELECT id FROM campagnes WHERE statut IN ('en_cours', 'programmee')")]
        if r.categorie == "fatal":
            self.arreter(toutes, f"Erreur de configuration SMTP ({r.code} {r.detail})".strip(), now)
            return "fatal"
        if r.categorie == "bloque":
            self.arreter(toutes, f"Problème de délivrabilité : le serveur refuse nos messages ({r.code} {r.detail[:120]})", now)
            return "bloque"
        derniers = [x["resultat"] for x in self.base.q(
            "SELECT resultat FROM tentatives WHERE campagne_id = ? AND mode = 'reel' ORDER BY id DESC LIMIT 20", (c["id"],))]
        consecutifs = 0
        for x in derniers:
            if x == "ok":
                break
            consecutifs += 1
        if consecutifs >= cfg.erreurs_consecutives_max:
            self.arreter([c["id"]], f"{consecutifs} erreurs d'affilée", now)
            return "consecutives"
        if len(derniers) >= 5:
            erreurs = sum(1 for x in derniers if x != "ok")
            if 100 * erreurs / len(derniers) > cfg.seuil_erreur_pourcent:
                self.arreter([c["id"]], f"Taux d'erreur anormal : {erreurs}/{len(derniers)} sur les derniers envois", now)
                return "taux"
        if len(derniers) >= 10:
            invalides = sum(1 for x in derniers if x in ("invalide", "rebond"))
            if 100 * invalides / len(derniers) > cfg.seuil_invalides_pourcent:
                self.arreter([c["id"]], f"Trop d'adresses invalides : {invalides}/{len(derniers)} (liste à nettoyer)", now)
                return "invalides"
        return None

    # ------------------------------------------------------------------ tick
    def activer_programmees(self, now) -> None:
        for c in self.base.q("SELECT * FROM campagnes WHERE statut = 'programmee' AND envoi_prevu_le <= ?", (iso(now),)):
            problemes = self.verifier() if self.verifier else []
            if problemes:
                self.base.ex("UPDATE campagnes SET statut = 'arretee', motif = ?, maj_le = ? WHERE id = ?",
                             ("Conditions non réunies au lancement : " + " ; ".join(problemes), iso(now), c["id"]))
                self.base.evenement("Lancement annulé : conditions non réunies", "alerte", c["id"], now)
            else:
                self.base.ex("UPDATE campagnes SET statut = 'en_cours', motif = '', maj_le = ? WHERE id = ?", (iso(now), c["id"]))
                self.base.evenement("Lancement de la campagne", "succes", c["id"], now)

    def desinscriptions_a_jour(self, now) -> bool:
        return self.synchro(now) if self.synchro else synchro.a_jour(self.base, self.cfg, now)

    def releve_boite(self, now) -> None:
        if not self.boite:
            return
        if self._derniere_releve and now - self._derniere_releve < timedelta(minutes=10):
            return
        self._derniere_releve = now
        try:
            self.boite(now)
        except Exception as e:      # noqa: BLE001
            self.base.evenement(f"Lecture de la boîte mail impossible : {e}", "alerte", None, now)

    def tick(self):
        with self._verrou:
            now = self.horloge()
            self.activer_programmees(now)
            actives = self.base.q("SELECT * FROM campagnes WHERE statut = 'en_cours' ORDER BY id")
            if not actives:
                return None
            apres = self.base.etat_get("prochain_envoi_apres")
            if apres and now < depuis_iso(apres):
                return None
            if not self.dans_fenetre(now) or self.quota_restant(now) <= 0:
                return None
            if not self.desinscriptions_a_jour(now):
                return None     # liste des désinscrits pas à jour : on n'envoie rien
            self.releve_boite(now)
            action = None
            for c in actives:
                action = self.prochaine_action(c, now)
                if action:
                    break
            if action is None:
                for c in actives:
                    if not any(self.reste(c, now).values()):
                        self.base.ex("UPDATE campagnes SET statut = 'terminee', motif = 'Séquence terminée', maj_le = ? WHERE id = ? AND statut = 'en_cours'",
                                     (iso(now), c["id"]))
                        self.base.evenement("Campagne terminée", "succes", c["id"], now)
                return None
            res = self.executer(action, now)
            if res["statut"] in ("exclu", "doublon"):
                return res
            pause = self.alea.uniform(self.cfg.intervalle_min_s, self.cfg.intervalle_max_s)
            self.base.etat_set("prochain_envoi_apres", iso(now + timedelta(seconds=pause)))
            res["coupe_circuit"] = self.coupe_circuit(action.campagne, res["resultat"], now)
            res["pause_s"] = pause
            return res

    def prochain_reveil(self, now):
        """Prochain instant où un tick peut faire quelque chose (sert à la simulation)."""
        t = now
        apres = self.base.etat_get("prochain_envoi_apres")
        if apres:
            t = max(t, depuis_iso(apres))
        actives = self.base.q("SELECT * FROM campagnes WHERE statut = 'en_cours' ORDER BY id")
        if not any(self.prochaine_action(c, t) for c in actives):
            echeances = [e for e in (self.prochaine_echeance(c) for c in actives) if e]
            t = max(t, min(echeances)) if echeances else t + timedelta(minutes=10)
        for _ in range(5):
            if self.quota_restant(t) <= 0:
                t = self.prochaine_ouverture(self.debut_jour(t) + timedelta(days=1))
                continue
            if not self.dans_fenetre(t):
                t = self.prochaine_ouverture(t)
                continue
            break
        return t if t > now else now + timedelta(seconds=30)

    # ------------------------------------------------------------- démarrage
    def demarrage(self) -> None:
        """Après un arrêt brutal : un envoi « en cours » a peut-être été accepté par le serveur.
        On le marque « incertain » et on ne le renvoie JAMAIS automatiquement."""
        now = self.horloge()
        for e in self.base.q("SELECT e.*, p.entreprise, c.nom FROM envois e JOIN prospects p ON p.id = e.prospect_id "
                             "JOIN campagnes c ON c.id = e.campagne_id WHERE e.statut = 'en_cours'"):
            self.base.ex("UPDATE envois SET statut = 'incertain', erreur = 'Application arrêtée pendant l''envoi' WHERE id = ?", (e["id"],))
            self.journal.ecrire(prospect={"id": e["prospect_id"], "entreprise": e["entreprise"]}, email=e["destinataire"],
                                quand=now, etape=e["etape"], statut="incertain", campagne=e["nom"], mode=e["mode"])
        if not self.cfg.auto_reprise:
            n = self.base.ex("UPDATE campagnes SET statut = 'interrompue', motif = 'Application redémarrée : cliquez sur Reprendre', maj_le = ? "
                             "WHERE statut = 'en_cours'", (iso(now),))
            if n:
                self.base.evenement(f"{n} campagne(s) interrompue(s) par le redémarrage", "alerte", None, now)

    def boucle(self, arret: threading.Event, pas: float = 5) -> None:
        while not arret.is_set():
            try:
                self.tick()
            except Exception as e:      # noqa: BLE001
                traceback.print_exc()
                try:
                    self.base.evenement(f"Erreur interne du moteur : {e}", "erreur")
                except Exception:   # noqa: BLE001
                    pass
            arret.wait(pas)

    # ---------------------------------------------------------------- test
    def envoyer_tests(self, c, prospects: list, now=None) -> list:
        """Mode test : tout part vers EMAIL_TEST, jamais vers un prospect."""
        now = now or self.horloge()
        dest = normaliser_email(self.cfg.email_test)
        if not email_valide(dest):
            raise ValueError("EMAIL_TEST n'est pas une adresse valide.")
        if self.base.q1("SELECT 1 FROM prospects WHERE email = ?", (dest,)):
            raise ValueError("EMAIL_TEST est l'adresse d'un prospect : choisissez une adresse à vous.")
        etapes = [1, 2] if a_relance(c) else [1]
        out = []
        for p in prospects:
            for etape in etapes:
                if self.quota_restant(now) <= 0:
                    out.append({"entreprise": p["entreprise"], "etape": etape, "statut": "quota atteint"})
                    return out
                lien = desinscription.lien(self.cfg, dest, 0)    # désinscrit l'adresse de test, pas le prospect
                msg = self.message(c, p, etape, dest, lien, prefixe="[TEST] ", test=True)
                assert msg["To"] == dest
                envoi_id = self.base.inserer(
                    "INSERT INTO envois (campagne_id, prospect_id, etape, mode, destinataire, statut, tentatives, objet, cree_le) "
                    "VALUES (?, ?, ?, 'test', ?, 'en_cours', 1, ?, ?)", (c["id"], p["id"], etape, dest, msg["Subject"], iso(now)))
                r = self.expediteur.envoyer(msg, dest)
                statut = self.enregistrer(envoi_id, c, p, etape, "test", r, now)
                out.append({"entreprise": p["entreprise"], "etape": etape, "objet": msg["Subject"], "statut": statut,
                            "code": r.code, "detail": r.detail})
        return out
