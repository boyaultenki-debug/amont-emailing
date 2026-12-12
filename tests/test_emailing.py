"""Tests du moteur d'emailing.  Lancer :  python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import http.client
import smtplib
import sqlite3
import unittest
from datetime import timedelta
from email import message_from_bytes, policy
from urllib.parse import parse_qs, urlsplit

from aide import LUNDI_9H, Banc, ServeurSMTPFactice, csv_prospects, ligne_csv, ENTETE

from moteur import boite, campagne, desinscription, prospects
from moteur.composition import construire
from moteur.envoi import ExpediteurSMTP, Resultat, classer
from moteur.personnalisation import rendre, variables_inconnues
from moteur.planificateur import Action


def parties(msg):
    texte = msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    return texte, html


# ====================================================================== 1
class T1_DryRun(unittest.TestCase):
    def test_simulation_complete_sans_envoi(self):
        b = Banc(n=5)
        prospects.modifier(b.base, 5, {"email": ""})        # un prospect sans email : doit être exclu
        cid = b.campagne()
        r = campagne.simuler(b.base, b.cfg, cid, now=LUNDI_9H)

        self.assertEqual(r["resume"]["initiaux"], 4)
        self.assertEqual(r["resume"]["relances"], 4)
        self.assertEqual(len(r["exclus"]), 1)
        self.assertIn("pas d'adresse email", r["exclus"][0]["raison"])
        # Les destinataires et les contenus prévus sont affichés
        self.assertTrue(all(a["email"] and a["objet"] for a in r["actions"]))
        self.assertIn("Voiron", r["actions"][0]["objet"])
        # Aucun email envoyé, la vraie base n'a pas bougé
        self.assertEqual(b.exp.envoyes, [])
        self.assertEqual(b.base.q1("SELECT COUNT(*) AS n FROM envois")["n"], 0)
        self.assertEqual(b.base.q1("SELECT COUNT(*) AS n FROM tentatives")["n"], 0)
        self.assertEqual(campagne.obtenir(b.base, cid)["statut"], "brouillon")
        self.assertFalse((b.dossier / "sent_log.csv").exists())

    def test_simulation_respecte_rythme_et_delai_de_relance(self):
        b = Banc(n=4, quota_jour=2)
        cid = b.campagne(delai_relance_jours=3)
        r = campagne.simuler(b.base, b.cfg, cid, now=LUNDI_9H)
        initiaux = [a for a in r["actions"] if a["etape"] == 1]
        # Quota 2/jour : 4 premiers emails sur 2 jours
        self.assertEqual(len({a["quand"][:9] for a in initiaux}), 2)
        self.assertEqual(r["resume"]["relances"], 4)


# ====================================================================== 2
class T2_TestTo(unittest.TestCase):
    def test_tout_part_vers_adresse_de_test(self):
        b = Banc(n=3)
        cid = b.campagne()
        res = campagne.tester(b.base, b.cfg, b.moteur, cid, nb=2)
        self.assertEqual(len(res), 4)                                          # 2 prospects x 2 étapes
        self.assertEqual({d for d, _ in b.exp.envoyes}, {"moi@test-perso.fr"})
        self.assertTrue(all(m["Subject"].startswith("[TEST] ") for _, m in b.exp.envoyes))
        self.assertEqual(b.envois("reel"), [])                                 # aucun envoi réel enregistré
        self.assertEqual(len(b.envois("test")), 4)
        # Le lien de désinscription du test vise l'adresse de test, pas le prospect
        lien = parse_qs(urlsplit(b.exp.envoyes[0][1]["List-Unsubscribe"].split(",")[0].strip("<> ")).query)["t"][0]
        self.assertEqual(desinscription.lire_jeton(b.cfg.secret_desinscription, lien), (0, "moi@test-perso.fr"))

    def test_refuse_si_adresse_de_test_est_un_prospect(self):
        b = Banc(n=2, email_test="contact1@artisan1.fr")
        cid = b.campagne()
        with self.assertRaises(ValueError):
            campagne.tester(b.base, b.cfg, b.moteur, cid)

    def test_bout_en_bout_par_smtp(self):
        srv = ServeurSMTPFactice()
        try:
            b = Banc(n=2, smtp_port=srv.port)
            cid = b.campagne()
            moteur = b.nouveau_moteur(ExpediteurSMTP(b.cfg, delai_s=5))
            res = campagne.tester(b.base, b.cfg, moteur, cid, nb=1)
            self.assertEqual([r["statut"] for r in res], ["envoye", "envoye"])
            self.assertEqual(len(srv.messages), 2)
            for exp, dests, data in srv.messages:
                self.assertEqual(dests, ["moi@test-perso.fr"])               # un seul destinataire, jamais de BCC
                self.assertEqual(exp, "paul@prospection-exemple.fr")
                msg = message_from_bytes(data, policy=policy.default)
                self.assertEqual(msg.get_content_type(), "multipart/alternative")
                texte, html = parties(msg)
                self.assertIn("https://exemple.fr/offre", texte)
                self.assertIn('href="https://exemple.fr/offre"', html)
                self.assertIn("List-Unsubscribe=One-Click", msg["List-Unsubscribe-Post"])
            relance = message_from_bytes(srv.messages[1][2], policy=policy.default)
            self.assertTrue(relance["In-Reply-To"] is None)                    # test : pas de fil réel
        finally:
            srv.fermer()


# ====================================================================== 3
class T3_Personnalisation(unittest.TestCase):
    def setUp(self):
        self.b = Banc(n=0)
        self.c = {**campagne.MODELE, "nom": "x"}

    def rendu(self, **p):
        prospect = {"id": 1, "entreprise": "Plomberie Dupont", "prenom": "", "ville": "Voiron", "metier": "plombier",
                    "message_perso": "", "source": "Google Maps", **p}
        return rendre(self.b.cfg, prospect, self.c, 1, "https://desinscription.exemple.fr/desinscription?t=abc")

    def test_prenom_entreprise_ville(self):
        r = self.rendu(prenom="Paul")
        self.assertTrue(r.texte.startswith("Bonjour Paul,"))
        self.assertIn("Plomberie Dupont", r.texte)
        self.assertEqual(r.objet, "Les nouveaux chantiers autour de Voiron")
        self.assertTrue(self.rendu().texte.startswith("Bonjour,\n"))

    def test_message_personnalise(self):
        self.assertIn("J'ai trouvé Plomberie Dupont en cherchant", self.rendu().texte)     # message par défaut
        r = self.rendu(message_perso="Bravo pour vos 40 avis Google, {{prenom}} !", prenom="Léa")
        self.assertIn("Bravo pour vos 40 avis Google, Léa !", r.texte)
        self.c["message_defaut"] = ""
        self.assertNotIn("\n\n\n", self.rendu().texte)                                     # paragraphe vide retiré

    def test_html_echappe_et_bouton(self):
        r = self.rendu(entreprise='<script>alert(1)</script> & Fils')
        self.assertNotIn("<script>", r.html)
        self.assertIn("&lt;script&gt;", r.html)
        self.assertIn('href="https://exemple.fr/offre"', r.html)
        self.assertIn("Découvrir le service", r.html)
        self.assertIn('name="viewport"', r.html)

    def test_mentions_et_desinscription_dans_les_deux_versions(self):
        r = self.rendu()
        for version in (r.texte, r.html):
            self.assertIn("Alertes Chantiers SAS", version)
            self.assertIn("SIREN 123 456 789", version)
            self.assertIn("desinscription.exemple.fr/desinscription?t=abc", version)
            self.assertIn("STOP", version)
            self.assertIn("Google Maps", version)

    def test_variables_inconnues_refusees(self):
        self.assertEqual(variables_inconnues("Bonjour {{prenon}} {{ville}}"), ["prenon"])
        with self.assertRaises(ValueError):
            campagne.enregistrer(self.b.base, {"nom": "x", "corps1": "Bonjour {{nom_client}}"})

    def test_en_tetes(self):
        r = self.rendu()
        msg = construire(self.b.cfg, r, "a@b.fr", "https://desinscription.exemple.fr/desinscription?t=abc")
        self.assertEqual(msg["To"], "a@b.fr")
        self.assertIsNone(msg["Bcc"])
        self.assertIsNone(msg["Cc"])
        self.assertTrue(msg["Message-ID"].endswith("@prospection-exemple.fr>"))
        self.assertIn("mailto:paul@prospection-exemple.fr?subject=STOP", msg["List-Unsubscribe"])
        texte, html = parties(msg)
        self.assertIn("Bonjour,", texte)
        self.assertIn("<table", html)


# ====================================================================== 4
class T4_Desinscription(unittest.TestCase):
    def test_jeton_signe(self):
        s = "s" * 40
        j = desinscription.jeton(s, "A@B.fr", 7)
        self.assertEqual(desinscription.lire_jeton(s, j), (7, "a@b.fr"))
        self.assertIsNone(desinscription.lire_jeton("autre" * 10, j))
        falsifie = desinscription.jeton(s, "x@y.fr", 7).split(".")[0] + "." + j.split(".")[1]
        self.assertIsNone(desinscription.lire_jeton(s, falsifie))
        self.assertIsNone(desinscription.lire_jeton(s, "n'importe quoi"))

    def test_page_publique_et_exclusion(self):
        from serveur import Application, demarrer
        b = Banc(n=3)
        app = Application(b.cfg, b.base, b.moteur, b.journal, b.exp)
        admin, public = demarrer(app, port_admin=0, port_public=0)
        try:
            port = public.server_address[1]
            j = desinscription.jeton(b.cfg.secret_desinscription, "contact2@artisan2.fr", 2)

            def req(methode, chemin, corps=None, entetes=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request(methode, chemin, body=corps, headers=entetes or {})
                r = c.getresponse()
                try:
                    return r.status, r.read().decode()
                finally:
                    c.close()

            code, page = req("GET", f"/desinscription?t={j}")
            self.assertEqual(code, 200)
            self.assertIn("Me désinscrire", page)
            self.assertFalse(b.base.est_supprime("contact2@artisan2.fr"))     # un simple GET ne suffit pas (robots)

            code, page = req("POST", f"/desinscription?t={j}", "", {"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(code, 200)
            self.assertTrue(b.base.est_supprime("contact2@artisan2.fr"))

            j3 = desinscription.jeton(b.cfg.secret_desinscription, "contact3@artisan3.fr", 3)
            code, _ = req("POST", f"/desinscription?t={j3}", "List-Unsubscribe=One-Click",
                          {"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(code, 200)                                          # RFC 8058 (Gmail / Yahoo)
            self.assertTrue(b.base.est_supprime("contact3@artisan3.fr"))

            self.assertEqual(req("GET", "/desinscription?t=faux")[0], 400)
            self.assertEqual(req("GET", "/api/etat")[0], 404)                    # l'admin n'est pas exposé ici

            cid = b.campagne()
            b.lancer(cid)
            b.derouler(jours=1)
            self.assertEqual([e["destinataire"] for e in b.envois() if e["etape"] == 1], ["contact1@artisan1.fr"])
        finally:
            for s in (admin, public):
                s.shutdown()
                s.server_close()


# ====================================================================== 5
class T5_Doublons(unittest.TestCase):
    def test_reimport_sans_doublon_et_sans_ecraser(self):
        b = Banc(n=3)
        prospects.modifier(b.base, 1, {"prenom": "Saisi à la main"})
        r = prospects.importer_csv(b.base, csv_prospects(3))
        self.assertEqual((r["crees"], r["maj"], r["inchanges"]), (0, 0, 3))
        self.assertEqual(b.base.q1("SELECT COUNT(*) AS n FROM prospects")["n"], 3)
        self.assertEqual(b.base.q1("SELECT prenom FROM prospects WHERE id = 1")["prenom"], "Saisi à la main")

    def test_meme_email_sur_deux_fiches(self):
        b = Banc(n=0)
        texte = "\n".join([ENTETE, ligne_csv(1, "A", email="dup@x.fr"), ligne_csv(2, "B", email="dup@x.fr")])
        r = prospects.importer_csv(b.base, texte)
        self.assertEqual(r["crees"], 2)
        self.assertEqual(len(r["doublons"]), 1)
        self.assertEqual(b.base.q1("SELECT COUNT(*) AS n FROM prospects WHERE email = 'dup@x.fr'")["n"], 1)

    def test_un_seul_email_par_etape_meme_en_insistant(self):
        b = Banc(n=3)
        cid = b.campagne()
        b.lancer(cid)
        b.derouler(jours=12)
        envois = b.envois()
        self.assertEqual(len(envois), 6)
        self.assertEqual(len({(e["prospect_id"], e["etape"]) for e in envois}), 6)
        self.assertEqual(campagne.obtenir(b.base, cid)["statut"], "terminee")
        avant = len(b.exp.envoyes)
        for _ in range(20):
            b.horloge.avancer(hours=1)
            b.moteur.tick()
        self.assertEqual(len(b.exp.envoyes), avant)
        with self.assertRaises(sqlite3.IntegrityError):                       # garde-fou au niveau de la base
            b.base.ex("INSERT INTO envois (campagne_id, prospect_id, etape, mode, destinataire, statut, cree_le) "
                      "VALUES (?, 1, 1, 'reel', 'x', 'envoye', 'x')", (cid,))

    def test_pas_deux_campagnes_pour_la_meme_personne(self):
        b = Banc(n=2)
        c1 = b.campagne("Une", relance=False)
        b.lancer(c1)
        b.derouler(jours=1)
        c2 = b.campagne("Deux", relance=False)
        ok, exclus = campagne.eligibilite(b.base, b.cfg, campagne.obtenir(b.base, c2), b.horloge())
        self.assertEqual(ok, [])
        self.assertEqual(len(exclus), 2)


# ====================================================================== 6
class T6_Reprise(unittest.TestCase):
    def test_redemarrage_puis_reprise(self):
        b = Banc(n=5)
        cid = b.campagne(relance=False)
        b.lancer(cid)
        b.horloge.avancer(minutes=5)
        b.moteur.tick()
        self.assertEqual(len(b.envois()), 2)
        # Crash pendant l'envoi au prospect 3 : la réservation existe, le résultat est inconnu
        b.base.ex("INSERT INTO envois (campagne_id, prospect_id, etape, mode, destinataire, statut, tentatives, cree_le) "
                  "VALUES (?, 3, 1, 'reel', 'contact3@artisan3.fr', 'en_cours', 1, '2026-12-14T08:10:00+00:00')", (cid,))

        # Redémarrage : nouveau moteur sur la même base
        b.moteur = b.nouveau_moteur()
        b.moteur.demarrage()
        self.assertEqual(campagne.obtenir(b.base, cid)["statut"], "interrompue")
        self.assertEqual(b.base.q1("SELECT statut FROM envois WHERE prospect_id = 3")["statut"], "incertain")
        b.horloge.avancer(minutes=10)
        self.assertIsNone(b.moteur.tick())                                    # rien ne repart tout seul

        campagne.changer(b.base, cid, "reprendre", "Test", verifier=None, now=b.horloge())
        b.derouler(jours=2)
        destinataires = [d for d, _ in b.exp.envoyes]
        self.assertEqual(sorted(destinataires), [f"contact{i}@artisan{i}.fr" for i in (1, 2, 4, 5)])   # 3 jamais renvoyé
        self.assertEqual(campagne.obtenir(b.base, cid)["statut"], "terminee")
        self.assertIn("incertain", (b.dossier / "sent_log.csv").read_text(encoding="utf-8-sig"))

    def test_reprise_exige_confirmation(self):
        b = Banc(n=2)
        cid = b.campagne()
        b.lancer(cid)
        campagne.changer(b.base, cid, "pause", now=b.horloge())
        with self.assertRaises(ValueError):
            campagne.changer(b.base, cid, "reprendre", "mauvais nom", verifier=None)


# ====================================================================== 7
class T7_ErreursSMTP(unittest.TestCase):
    def test_classement(self):
        cas = [
            (smtplib.SMTPRecipientsRefused({"a@b": (550, b"5.1.1 User unknown")}), "invalide"),
            (smtplib.SMTPRecipientsRefused({"a@b": (451, b"4.7.1 Greylisted")}), "temporaire"),
            (smtplib.SMTPRecipientsRefused({"a@b": (550, b"5.7.1 Message rejected as spam")}), "bloque"),
            (smtplib.SMTPDataError(554, b"Transaction failed"), "bloque"),
            (smtplib.SMTPDataError(552, b"5.2.2 Mailbox full"), "invalide"),
            (smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad credentials"), "fatal"),
            (smtplib.SMTPSenderRefused(553, b"5.7.1 Sender not allowed", "x"), "fatal"),
            (smtplib.SMTPServerDisconnected("perdu"), "temporaire"),
            (ConnectionRefusedError(61, "refusé"), "temporaire"),
            (TimeoutError("délai"), "temporaire"),
        ]
        for exc, attendu in cas:
            with self.subTest(exc=exc):
                self.assertEqual(classer(exc).categorie, attendu)
        self.assertEqual(classer(cas[0][0]).code, "550 5.1.1")

    def test_adresse_invalide_ecartee_et_campagne_continue(self):
        b = Banc(n=3, scenario={"contact2@artisan2.fr": smtplib.SMTPRecipientsRefused({"x": (550, b"5.1.1 Unknown")})})
        cid = b.campagne(relance=False)
        b.lancer(cid)
        b.derouler(jours=1)
        self.assertEqual(b.base.q1("SELECT statut FROM prospects WHERE id = 2")["statut"], "invalide")
        self.assertTrue(b.base.est_supprime("contact2@artisan2.fr"))
        self.assertEqual([e["statut"] for e in b.envois()], ["envoye", "echoue", "envoye"])
        self.assertIn("550 5.1.1", (b.dossier / "sent_log.csv").read_text(encoding="utf-8-sig"))

    def test_erreur_temporaire_reessayee(self):
        b = Banc(n=1, scenario={"contact1@artisan1.fr": [smtplib.SMTPRecipientsRefused({"x": (451, b"4.7.1 Try later")})]})
        cid = b.campagne(relance=False)
        b.lancer(cid)
        e = b.envois()[0]
        self.assertEqual((e["statut"], e["tentatives"]), ("en_attente", 1))
        b.horloge.avancer(minutes=5)
        b.moteur.tick()
        self.assertEqual(b.envois()[0]["statut"], "en_attente")             # trop tôt (15 min)
        b.horloge.avancer(minutes=11)
        b.moteur.tick()
        e = b.envois()[0]
        self.assertEqual((e["statut"], e["tentatives"]), ("envoye", 2))
        self.assertEqual(len(b.envois()), 1)

    def test_blocage_delivrabilite_arrete_tout(self):
        b = Banc(n=3, scenario={"contact1@artisan1.fr": smtplib.SMTPDataError(550, b"5.7.1 Our system has detected spam")})
        cid = b.campagne()
        b.lancer(cid)
        c = campagne.obtenir(b.base, cid)
        self.assertEqual(c["statut"], "arretee")
        self.assertIn("délivrabilité", c["motif"])
        b.derouler(jours=1)
        self.assertEqual(len(b.exp.envoyes), 1)

    def test_identifiants_refuses_arrete_tout(self):
        b = Banc(n=2, scenario={"contact1@artisan1.fr": smtplib.SMTPAuthenticationError(535, b"Bad credentials")})
        cid = b.campagne()
        b.lancer(cid)
        self.assertEqual(campagne.obtenir(b.base, cid)["statut"], "arretee")

    def test_erreurs_en_serie_coupent_la_campagne(self):
        panne = smtplib.SMTPServerDisconnected("perdu")
        b = Banc(n=6, scenario={f"contact{i}@artisan{i}.fr": [panne] * 5 for i in range(1, 7)})
        cid = b.campagne(relance=False)
        b.lancer(cid)
        b.derouler(jours=1)
        c = campagne.obtenir(b.base, cid)
        self.assertEqual(c["statut"], "arretee")
        self.assertIn("erreurs d'affilée", c["motif"])
        self.assertEqual(len(b.exp.envoyes), 3)

    def test_taux_d_invalides_anormal(self):
        refus = smtplib.SMTPRecipientsRefused({"x": (550, b"5.1.1 Unknown")})
        b = Banc(n=12, scenario={f"contact{i}@artisan{i}.fr": refus for i in (2, 4, 6, 8, 10)}, erreurs_consecutives_max=10,
                 seuil_erreur_pourcent=90)
        cid = b.campagne(relance=False)
        b.lancer(cid)
        b.derouler(jours=1)
        self.assertIn("adresses invalides", campagne.obtenir(b.base, cid)["motif"])

    def test_refus_reel_par_le_serveur(self):
        srv = ServeurSMTPFactice(refus={"contact1@artisan1.fr": "550 5.1.1 <contact1@artisan1.fr>: User unknown"})
        try:
            b = Banc(n=2, smtp_port=srv.port)
            b.moteur = b.nouveau_moteur(ExpediteurSMTP(b.cfg, delai_s=5))
            cid = b.campagne(relance=False)
            b.lancer(cid)
            b.derouler(jours=1)
            self.assertEqual([e["statut"] for e in b.envois()], ["echoue", "envoye"])
            self.assertEqual(b.envois()[0]["code_erreur"], "550 5.1.1")
            self.assertEqual([d for _, d, _ in srv.messages], [["contact2@artisan2.fr"]])
        finally:
            srv.fermer()

    def test_serveur_injoignable(self):
        b = Banc(n=1, smtp_port=1)
        r = ExpediteurSMTP(b.cfg, delai_s=2).tester_connexion()
        self.assertEqual((r.categorie, r.code), ("temporaire", "CONNEXION"))


# ====================================================================== 8
class T8_Limites(unittest.TestCase):
    def test_intervalle_aleatoire_entre_deux_emails(self):
        b = Banc(n=6)
        cid = b.campagne(relance=False)
        b.lancer(cid)
        b.horloge.avancer(seconds=60)
        self.assertIsNone(b.moteur.tick())                                    # moins de 2 min : rien
        b.derouler(jours=1)
        dates = [e["envoye_le"] for e in b.envois()]
        from moteur.outils import depuis_iso
        ecarts = [(depuis_iso(b2) - depuis_iso(a)).total_seconds() for a, b2 in zip(dates, dates[1:])]
        self.assertEqual(len(ecarts), 5)
        self.assertTrue(all(120 <= e <= 241 for e in ecarts), ecarts)
        self.assertGreater(len(set(int(e) for e in ecarts)), 1)              # vraiment aléatoire

    def test_quota_quotidien(self):
        b = Banc(n=5, quota_jour=2)
        cid = b.campagne(relance=False)
        b.lancer(cid)
        for _ in range(30):
            b.horloge.avancer(minutes=5)
            b.moteur.tick()
        self.assertEqual(len(b.envois()), 2)                                  # lundi : 2 seulement
        b.horloge.t = LUNDI_9H + timedelta(days=1)
        b.derouler(jours=1)
        self.assertEqual(len(b.envois()), 4)                                  # mardi : 2 de plus

    def test_plage_horaire_et_week_end(self):
        b = Banc(n=3)
        cid = b.campagne(relance=False)
        b.horloge.t = LUNDI_9H + timedelta(hours=10)                          # 19 h
        b.lancer(cid)
        self.assertEqual(b.envois(), [])
        b.horloge.t = LUNDI_9H - timedelta(days=2) + timedelta(hours=2)       # samedi 11 h
        self.assertIsNone(b.moteur.tick())
        b.horloge.t = LUNDI_9H + timedelta(days=1)                            # mardi 9 h
        b.moteur.tick()
        self.assertEqual(len(b.envois()), 1)


# ====================================================================== 9
def reponse(de, sujet, texte, en_reponse_a="", entetes=""):
    lignes = [f"From: {de}", "To: paul@prospection-exemple.fr", f"Subject: {sujet}", f"Message-ID: <{abs(hash((de, sujet, texte)))}@client>"]
    if en_reponse_a:
        lignes += [f"In-Reply-To: {en_reponse_a}", f"References: {en_reponse_a}"]
    if entetes:
        lignes.append(entetes)
    return ("\r\n".join(lignes) + "\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n" + texte).encode()


class T9_Exclusions(unittest.TestCase):
    def preparer(self):
        b = Banc(n=4)
        cid = b.campagne(delai_relance_jours=2)
        b.lancer(cid)
        b.derouler(jours=1)
        self.assertEqual(len(b.envois()), 4)
        return b, cid

    def test_repondu_stop_auto_rebond(self):
        b, cid = self.preparer()
        mid = {e["prospect_id"]: e["message_id"] for e in b.envois()}
        now = b.horloge()
        # 1 : vraie réponse (qui cite notre pied de page contenant « STOP ») → a répondu, pas désinscrit
        r = boite.analyser(b.base, reponse("contact1@artisan1.fr", "Re: permis", "Oui, intéressé !\n\nLe lun. 14 déc. 2026, Paul a écrit :\n> répondez « STOP »", mid[1]), now)
        self.assertEqual(r["type"], "reponse")
        self.assertFalse(b.base.est_supprime("contact1@artisan1.fr"))
        # 2 : STOP → liste de suppression
        self.assertEqual(boite.analyser(b.base, reponse("autre-adresse@artisan2.fr", "Re: permis", "STOP merci", mid[2]), now)["type"], "stop")
        self.assertTrue(b.base.est_supprime("contact2@artisan2.fr"))
        # 3 : absence du bureau → ignorée, la relance partira
        self.assertEqual(boite.analyser(b.base, reponse("contact3@artisan3.fr", "Réponse automatique : absent", "Je suis absent",
                                                        mid[3], "Auto-Submitted: auto-replied"), now)["type"], "auto")
        # 4 : rebond définitif
        dsn = ("From: MAILER-DAEMON@mx.exemple\r\nSubject: Undelivered\r\nMessage-ID: <dsn1@mx>\r\n"
               "Content-Type: multipart/report; report-type=delivery-status; boundary=XX\r\n\r\n--XX\r\nContent-Type: text/plain\r\n\r\nEchec\r\n"
               "--XX\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; mx\r\n\r\nFinal-Recipient: rfc822; contact4@artisan4.fr\r\n"
               "Action: failed\r\nStatus: 5.1.1\r\n--XX--\r\n").encode()
        self.assertEqual(boite.analyser(b.base, dsn, now)["type"], "rebond")
        self.assertEqual(b.base.q1("SELECT statut FROM prospects WHERE id = 4")["statut"], "invalide")
        # Un message déjà traité ne compte pas deux fois
        self.assertEqual(boite.analyser(b.base, dsn, now)["type"], "deja_traite")

        b.derouler(jours=4)
        relances = [e["prospect_id"] for e in b.envois() if e["etape"] == 2]
        self.assertEqual(relances, [3])                                       # seul l'absent est relancé
        relance = [m for d, m in b.exp.envoyes if d == "contact3@artisan3.fr"][-1]
        self.assertEqual(relance["In-Reply-To"], mid[3])                     # même fil de discussion

    def test_marque_a_la_main(self):
        b, cid = self.preparer()
        prospects.changer_statut(b.base, 1, "repondu")
        b.base.supprimer_email("contact2@artisan2.fr", "manuel")
        b.derouler(jours=4)
        self.assertEqual(sorted(e["prospect_id"] for e in b.envois() if e["etape"] == 2), [3, 4])

    def test_verification_juste_avant_envoi(self):
        b = Banc(n=2)
        cid = b.campagne(relance=False)
        campagne.programmer(b.base, b.cfg, cid, "2026-12-14T09:00", "Test", verifier=None, verifier_domaine=None, now=b.horloge())
        b.moteur.activer_programmees(b.horloge())
        c = campagne.obtenir(b.base, cid)
        action = b.moteur.prochaine_action(c, b.horloge())                   # prospect choisi…
        b.base.supprimer_email(action.prospect["email"], "desinscription")    # …puis désinscrit à la dernière seconde
        self.assertEqual(b.moteur.executer(action, b.horloge())["statut"], "exclu")
        self.assertEqual(b.exp.envoyes, [])

    def test_domaine_sans_serveur_mail(self):
        b = Banc(n=2)
        cid = b.campagne()
        r = campagne.programmer(b.base, b.cfg, cid, "2026-12-14T09:00", "Test", verifier=None,
                                verifier_domaine=lambda d: d != "artisan1.fr", now=b.horloge())
        self.assertEqual(r["domaines_sans_mx"], ["contact1@artisan1.fr"])
        self.assertEqual(b.base.q1("SELECT statut FROM prospects WHERE id = 1")["statut"], "invalide")


# ============================================================ sécurité / API
class T10_Interface(unittest.TestCase):
    def test_api_protegee(self):
        from serveur import Application, demarrer
        b = Banc(n=2)
        app = Application(b.cfg, b.base, b.moteur, b.journal, b.exp)
        admin, public = demarrer(app, port_admin=0, port_public=0)
        port = admin.server_address[1]
        try:
            def req(chemin, entetes=None, methode="GET", corps=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.request(methode, chemin, body=corps, headers={"Host": f"127.0.0.1:{port}", **(entetes or {})})
                r = c.getresponse()
                try:
                    return r.status, r.read().decode()
                finally:
                    c.close()
            self.assertEqual(req("/api/etat")[0], 401)
            self.assertEqual(req("/api/etat", {"Host": "evil.com"})[0], 403)        # DNS rebinding
            code, page = req("/")
            self.assertEqual(code, 200)
            self.assertIn(app.jeton, page)
            jeton = {"X-Jeton": app.jeton, "Content-Type": "application/json"}
            self.assertEqual(req("/api/etat", jeton)[0], 200)
            import json
            code, corps = req("/api/campagnes", jeton, "POST", json.dumps({"nom": "API"}))
            self.assertEqual(code, 200, corps)
            cid = json.loads(corps)["id"]
            code, corps = req(f"/api/campagnes/{cid}/programmer", jeton, "POST", json.dumps({"quand": "2026-12-14T09:00", "confirmation": "pas le nom"}))
            self.assertEqual(code, 400)
            self.assertIn("Confirmation incorrecte", corps)
            self.assertEqual(req(f"/api/campagnes/{cid}/simuler", jeton, "POST", "{}")[0], 200)
        finally:
            for s in (admin, public):
                s.shutdown()
                s.server_close()


if __name__ == "__main__":
    unittest.main()
