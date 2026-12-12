"""Outils communs aux tests : configuration fictive, base temporaire, horloge, faux serveur SMTP."""
from __future__ import annotations

import socket
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RACINE), str(RACINE / "web")]

from moteur import campagne, config                     # noqa: E402
from moteur.envoi import ExpediteurSimulation            # noqa: E402
from moteur.journal import Journal                       # noqa: E402
from moteur.planificateur import Moteur                  # noqa: E402
from moteur.prospects import importer_csv                # noqa: E402
from moteur.stockage import Base                         # noqa: E402

# Lundi 14 décembre 2026, 9 h 00 à Paris
LUNDI_9H = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)

ENTETE = "N°;Type;Métier;Nom;Téléphone;Ville;Adresse;Avis Google;Note;Catégorie Google;Activités;Description;Site;Lien Maps;Trouvé via;Qui appelle;Statut;Notes;Email;Prénom"


def ligne_csv(i, nom, ville="Voiron", metier="plombier", email="", prenom="", statut="À appeler"):
    maps = f"https://www.google.com/maps/search/?api=1&query=x&query_place_id=PLACE{i}"
    return f"{i};Artisan;{metier};{nom};+33 6 00 00 00 0{i % 10};{ville};1 rue X;10;4.5;Plombier;;;https://site{i}.fr;{maps};{metier} · {ville};Associé 1;{statut};;{email};{prenom}"


def csv_prospects(n=5) -> str:
    lignes = [ENTETE] + [ligne_csv(i, f"Entreprise {i}", email=f"contact{i}@artisan{i}.fr", prenom="Paul" if i == 1 else "")
                         for i in range(1, n + 1)]
    return "﻿" + "\n".join(lignes) + "\n"


def config_test(dossier, **surcharges):
    env = {
        "SMTP_HOTE": "127.0.0.1", "SMTP_PORT": "2525", "SMTP_SECURITE": "aucune",
        "EXPEDITEUR_EMAIL": "paul@prospection-exemple.fr", "EXPEDITEUR_NOM": "Paul Martin",
        "REPONDRE_A": "paul@prospection-exemple.fr", "DOMAINE_PRINCIPAL": "exemple.fr",
        "SOCIETE_RAISON_SOCIALE": "Alertes Chantiers SAS", "SOCIETE_SIREN": "123 456 789",
        "SOCIETE_ADRESSE": "1 rue de la Paix, 38000 Grenoble", "SOCIETE_CONTACT": "contact@exemple.fr",
        "LIEN_LANDING": "https://exemple.fr/offre", "URL_DESINSCRIPTION": "https://desinscription.exemple.fr",
        "SECRET_DESINSCRIPTION": "s" * 40, "EMAIL_TEST": "moi@test-perso.fr", "QUOTA_JOUR": "50",
        "DOSSIER_DONNEES": str(dossier),
    }
    env.update({k.upper(): str(v) for k, v in surcharges.items()})
    return config.charger(env)


class Horloge:
    def __init__(self, t=LUNDI_9H):
        self.t = t

    def __call__(self):
        return self.t

    def avancer(self, **kw):
        self.t += timedelta(**kw)
        return self.t


class Banc:
    """Une base, une config, un moteur avec expéditeur simulé et horloge contrôlée."""

    def __init__(self, n=5, scenario=None, **cfg):
        self.dossier = Path(tempfile.mkdtemp())
        self.cfg = config_test(self.dossier, **cfg)
        self.base = Base(self.dossier / "t.sqlite3")
        self.journal = Journal(self.dossier / "sent_log.csv", self.cfg.tz)
        self.horloge = Horloge()
        self.exp = ExpediteurSimulation(scenario)
        self.moteur = self.nouveau_moteur()
        if n:
            importer_csv(self.base, csv_prospects(n))

    def nouveau_moteur(self, exp=None):
        import random
        return Moteur(self.base, self.cfg, exp or self.exp, self.journal, horloge=self.horloge, alea=random.Random(1))

    def campagne(self, nom="Test", relance=True, **champs):
        d = {"nom": nom, **champs}
        if not relance:
            d.update(objet2="", corps2="")
        return campagne.enregistrer(self.base, d, quand=self.horloge())

    def lancer(self, cid):
        campagne.programmer(self.base, self.cfg, cid, self.horloge().astimezone(self.cfg.tz).replace(tzinfo=None).isoformat(),
                            campagne.obtenir(self.base, cid)["nom"], verifier=None, verifier_domaine=None, now=self.horloge())
        self.moteur.tick()      # activation (et premier envoi)

    def derouler(self, jours=10, pas_minutes=1):
        """Fait tourner le moteur en sautant directement au prochain instant utile."""
        fin = self.horloge() + timedelta(days=jours)
        while self.horloge() < fin:
            self.moteur.tick()
            self.horloge.t = self.moteur.prochain_reveil(self.horloge())

    def envois(self, mode="reel"):
        return self.base.q("SELECT * FROM envois WHERE mode = ? ORDER BY id", (mode,))


class ServeurSMTPFactice:
    """Mini serveur SMTP local : vraie connexion réseau, rien ne sort de la machine."""

    def __init__(self, refus=None):
        self.refus = {k.lower(): v for k, v in (refus or {}).items()}
        self.messages = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self._actif = True
        threading.Thread(target=self._boucle, daemon=True).start()

    def fermer(self):
        self._actif = False
        self.sock.close()

    def _boucle(self):
        while self._actif:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn):
        f = conn.makefile("rb")
        w = lambda s: conn.sendall(s.encode() + b"\r\n")     # noqa: E731
        w("220 factice ESMTP")
        expediteur, dests = None, []
        try:
            while True:
                ligne = f.readline()
                if not ligne:
                    break
                cmd = ligne.decode("utf-8", "replace").strip()
                up = cmd.upper()
                if up.startswith(("EHLO", "HELO")):
                    w("250-factice")
                    w("250 8BITMIME")
                elif up.startswith("MAIL FROM"):
                    expediteur, dests = cmd.split(":", 1)[1].strip(" <>"), []
                    w("250 OK")
                elif up.startswith("RCPT TO"):
                    adr = cmd.split(":", 1)[1].strip(" <>").lower()
                    if adr in self.refus:
                        w(self.refus[adr])
                    else:
                        dests.append(adr)
                        w("250 OK")
                elif up == "DATA":
                    w("354 Envoyez")
                    lignes = []
                    while True:
                        l = f.readline()
                        if l in (b".\r\n", b".\n", b""):
                            break
                        lignes.append(l)
                    self.messages.append((expediteur, dests, b"".join(lignes)))
                    w("250 OK id=factice")
                elif up == "RSET":
                    w("250 OK")
                elif up == "QUIT":
                    w("221 Au revoir")
                    break
                else:
                    w("250 OK")
        finally:
            conn.close()
