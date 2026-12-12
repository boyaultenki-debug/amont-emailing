"""Tests de la prospection automatique : sites servis en local, source simulée, IA factice (aucun réseau, aucun coût)."""
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from aide import Banc

from moteur import campagne, collecte, ia, pipeline, redaction, suivi
from moteur.sources import Candidat, SourceListe
from moteur.web import Navigateur, PageRefusee

OFFRE = "Création et refonte de sites web pour artisans, livrés en deux semaines, avec un tarif fixe annoncé à l'avance."

SITES = {
    # Site ancien : pas de viewport, copyright 2012, adresse sur la page contact
    "/a/": '<html><head><title>Plomberie Alpha</title></head><body><h1>Plomberie Alpha</h1><p>Dépannage et chauffage depuis 1990.</p>'
           '<a href="/a/contact">Contact</a><p>© 2012 Plomberie Alpha</p></body></html>',
    "/a/contact": '<html><body><p>Écrivez-nous : <a href="mailto:contact@plomberie-alpha.fr">nous écrire</a></p>'
                  '<form><input name="n"><textarea name="m"></textarea></form><a href="tel:+33600000000">Appeler</a></body></html>',
    # Site moderne, adresse masquée volontairement : elle ne doit PAS être décodée
    "/c/": '<html><head><meta name="viewport" content="width=device-width"><title>Chauffage Charlie</title></head>'
           '<body><p>Écrivez à contact [at] charlie-chauffage [point] fr</p><p>© 2026</p></body></html>',
    # Site interdit aux robots
    "/b/": '<html><body><a href="mailto:contact@bravo.fr">x</a></body></html>',
}
ROBOTS = "User-agent: *\nDisallow: /b/\n"


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/robots.txt":
            corps, type_ = ROBOTS.encode(), "text/plain"
        elif self.path in SITES:
            corps, type_ = SITES[self.path].encode(), "text/html; charset=utf-8"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)


class NavTest(Navigateur):
    """Sites locaux autorisés ; geo.api.gouv.fr simulé."""
    def json(self, url, donnees=None, entetes=None, delai=90):
        if "geo.api.gouv.fr" in url:
            return [{"nom": "Voiron", "code": "38563", "codeDepartement": "38", "population": 20000}]
        raise AssertionError("aucun autre appel réseau attendu : " + url)


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srvs = []
        for _ in range(3):          # un serveur (donc un « site ») par entreprise
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            cls.srvs.append(srv)
        cls.urls = [f"http://127.0.0.1:{s.server_address[1]}" for s in cls.srvs]
        cls.url = cls.urls[0]

    @classmethod
    def tearDownClass(cls):
        for srv in cls.srvs:
            srv.shutdown()
            srv.server_close()

    def setUp(self):
        self.b = Banc(n=0, collecte_delai_s=0, email_confiance_min=45, offre_description=OFFRE)
        self.nav = NavTest(self.b.cfg, self.b.base, autoriser_local=True)
        u = self.urls
        self.candidats = [
            Candidat("osm:node/1", "Plomberie Alpha", "plombier", "Voiron", site=u[0] + "/a/", source="OSM"),
            Candidat("osm:node/2", "Bravo Sanitaire", "plombier", "Voiron", site=u[1] + "/b/", source="OSM"),
            Candidat("osm:node/3", "Chauffage Charlie", "plombier", "Voiron", site=u[2] + "/c/", source="OSM"),
            Candidat("osm:node/4", "Delta Plomberie", "plombier", "Voiron", email="delta.plomberie@gmail.com", source="OSM"),
            Candidat("osm:node/5", "Plomberie Alpha", "plombier", "Voiron", site=u[0] + "/a/", source="OSM"),   # doublon
        ]
        self.ia = ia.FournisseurFactice()

    def tearDown(self):
        self.b.base.fermer()

    def pipeline(self):
        return pipeline.Pipeline(self.b.base, self.b.cfg, nav=self.nav, source=SourceListe(self.candidats),
                                 fournisseur=self.ia, verifier_mx=lambda d: True)

    def lancer(self, **c):
        p = self.pipeline()
        crit = pipeline.normaliser_criteres({"metiers": "plombier", "zone": "Voiron", "nombre": 10, **c}, self.b.cfg)
        return p.executer(p.creer(crit), crit)


class P1_Collecte(Fixture):
    def test_faits_objectifs(self):
        col = collecte.collecter(self.nav, self.url + "/a/", verifier_mx=lambda d: True)
        f = col.faits()["site"]
        self.assertTrue(f["accessible"])
        self.assertFalse(f["balise_viewport_mobile"])
        self.assertEqual(f["annee_copyright_la_plus_recente"], 2012)
        self.assertTrue(f["formulaire_de_contact"])
        self.assertTrue(f["telephone_cliquable"])
        self.assertEqual(col.emails[0]["email"], "contact@plomberie-alpha.fr")
        self.assertIn("/a/contact", col.emails[0]["source"])

    def test_robots_respecte(self):
        self.assertFalse(self.nav.autorise(self.url + "/b/"))
        with self.assertRaises(PageRefusee):
            self.nav.page(self.url + "/b/", collecte.analyser_page)

    def test_adresse_masquee_non_decodee(self):
        col = collecte.collecter(self.nav, self.url + "/c/", verifier_mx=lambda d: True)
        self.assertEqual(col.emails, [])

    def test_fiabilite(self):
        haut, _ = collecte.evaluer_email("contact@alpha.fr", "alpha.fr", "lien mailto", "contact", lambda d: True)
        webmail, _ = collecte.evaluer_email("alpha38@orange.fr", "alpha.fr", "texte de la page", "accueil", lambda d: True)
        tiers, notes = collecte.evaluer_email("contact@agence-web.fr", "alpha.fr", "texte de la page", "accueil", lambda d: True)
        self.assertGreater(haut, webmail)
        self.assertGreater(webmail, tiers)
        self.assertTrue(any("agence" in n for n in notes))
        for exclu in ("noreply@alpha.fr", "logo@2x.png", "contact@alpha.fr"):
            mx = (lambda d: False) if exclu == "contact@alpha.fr" else (lambda d: True)
            self.assertEqual(collecte.evaluer_email(exclu, "alpha.fr", "texte", "", mx)[0], 0, exclu)

    def test_cache_pas_de_deuxieme_visite(self):
        collecte.collecter(self.nav, self.url + "/a/", verifier_mx=lambda d: True)
        n = self.nav.requetes
        collecte.collecter(NavTest(self.b.cfg, self.b.base, autoriser_local=True), self.url + "/a/", verifier_mx=lambda d: True)
        self.assertEqual(self.nav.requetes, n)

    def test_adresses_privees_refusees_hors_tests(self):
        nav = Navigateur(self.b.cfg)
        with self.assertRaises(PageRefusee):
            nav.page(self.url + "/a/", collecte.analyser_page)


class P2_Pipeline(Fixture):
    def test_bout_en_bout(self):
        r = self.lancer(auto_campagne=True)
        p = r["progression"]
        self.assertEqual(r["qualifies"], 2)                 # Alpha (site) + Delta (email publié OSM)
        self.assertEqual(p["doublons"], 1)
        self.assertEqual(p["sans_email"], 2)               # Bravo (robots.txt) + Charlie (adresse masquée)
        self.assertEqual(self.ia.appels, 2)                # IA appelée seulement avec une adresse fiable
        emails = {x["entreprise"]: x["email"] for x in self.b.base.q("SELECT entreprise, email FROM prospects")}
        self.assertEqual(emails["Plomberie Alpha"], "contact@plomberie-alpha.fr")
        self.assertEqual(emails["Bravo Sanitaire"], "")    # jamais inventée
        self.assertEqual(emails["Chauffage Charlie"], "")
        msgs = self.b.base.q("SELECT statut FROM messages")
        self.assertTrue(msgs and all(m["statut"] == "en_attente" for m in msgs))
        c = campagne.obtenir(self.b.base, r["campagne_id"])
        self.assertEqual((c["contenu"], c["statut"]), ("ia", "brouillon"))
        self.assertEqual(self.b.base.q1("SELECT COUNT(*) AS n FROM envois")["n"], 0)

    def test_pas_de_doublon_entre_recherches(self):
        self.lancer()
        r = self.lancer()
        self.assertEqual(r["qualifies"], 0)
        self.assertEqual(r["progression"]["doublons"], 5)
        self.assertEqual(self.b.base.q1("SELECT COUNT(*) AS n FROM prospects")["n"], 4)

    def test_opposition_respectee(self):
        self.b.base.supprimer_email("contact@plomberie-alpha.fr", "desinscription")
        self.lancer()
        p = self.b.base.q1("SELECT email, note_statut FROM prospects WHERE entreprise = 'Plomberie Alpha'")
        self.assertEqual(p["email"], "")
        self.assertIn("suppression", p["note_statut"])

    def test_offre_obligatoire(self):
        b = Banc(n=0, offre_description="trop court")
        with self.assertRaises(ValueError):
            pipeline.normaliser_criteres({"metiers": "plombier", "zone": "Voiron", "nombre": 5}, b.cfg)

    def test_dry_run_n_enregistre_rien(self):
        avant = self.b.base.q1("SELECT COUNT(*) AS n FROM prospects")["n"]
        r = pipeline.simuler(self.b.base, self.b.cfg, {"metiers": "plombier", "zone": "Voiron", "nombre": 10},
                             nav=self.nav, source=SourceListe(self.candidats), verifier_mx=lambda d: True)
        self.assertEqual(r["qualifies"], 2)
        self.assertEqual(self.b.base.q1("SELECT COUNT(*) AS n FROM prospects")["n"], avant)
        self.assertEqual(self.b.base.q1("SELECT COUNT(*) AS n FROM recherches")["n"], 0)
        with self.assertRaises(ValueError):       # Apify (payant) refusé en dry-run
            pipeline.simuler(self.b.base, self.b.cfg, {"metiers": "plombier", "zone": "Voiron", "nombre": 5, "source": "apify"})


class P3_IA(Fixture):
    FAITS = {"site": {"url": "https://x.fr", "accessible": True, "balise_viewport_mobile": True, "https": True,
                      "annee_copyright_la_plus_recente": 2026, "titre": "Plomberie Alpha"}}
    FICHE = {"nom": "Plomberie Alpha", "ville": "Voiron"}

    def donnees(self, **surcharges):
        d = {
            "activite": "plomberie", "prestations": [], "positionnement": "", "presence_en_ligne": "", "qualite_site": "",
            "observations": [{"fait": "titre du site", "preuve": "Plomberie Alpha"}],
            "angle": {"type": "autre_opportunite", "resume": "x", "justification": "y"},
            "email1": {"objet": "Une question pour Plomberie Alpha",
                       "corps": "Plomberie Alpha apparaît parmi les plombiers de Voiron. " + "Nous aidons les artisans à présenter leurs services. " * 8},
            "email2": {"objet": "Dernier message", "corps": "Un dernier mot, sans insister : si le sujet ne vous concerne pas, dites-le et je n'écrirai plus. " * 2},
            "a_verifier": [],
        }
        d.update(surcharges)
        return d

    def test_email_propre_sans_avertissement(self):
        d, av = ia.controler(self.donnees(), self.FAITS, self.FICHE, [])
        self.assertEqual(av, [])
        self.assertIn("{{lien_landing}}", d["email1"]["corps"])       # ajouté s'il manque

    def test_invention_detectee(self):
        d = self.donnees(observations=[{"fait": "site lent", "preuve": "temps de chargement 8 secondes"}],
                         angle={"type": "responsive", "resume": "", "justification": ""})
        d["email1"]["corps"] = "Je me permets de vous écrire. " + d["email1"]["corps"]
        _, av = ia.controler(d, self.FAITS, self.FICHE, [])
        texte = " ".join(av)
        self.assertIn("Preuve introuvable", texte)
        self.assertIn("mobile", texte)
        self.assertIn("je me permets", texte)

    def test_relation_existante_et_relance_identique(self):
        d = self.donnees()
        d["email1"]["objet"] = "Re : notre échange"
        d["email2"] = dict(d["email1"])
        _, av = ia.controler(d, self.FAITS, self.FICHE, [])
        self.assertTrue(any("Re :" in a for a in av))
        self.assertTrue(any("ressemble trop" in a for a in av))

    def test_debut_repete_signale(self):
        d = self.donnees()
        _, av = ia.controler(d, self.FAITS, self.FICHE, [d["email1"]["corps"]])
        self.assertTrue(any("commence comme" in a for a in av))

    def test_cache_un_seul_appel(self):
        f = ia.FournisseurFactice()
        r1 = ia.analyser(self.b.base, f, OFFRE, self.FICHE, self.FAITS, [])
        r2 = ia.analyser(self.b.base, f, OFFRE, self.FICHE, self.FAITS, [])
        self.assertEqual(f.appels, 1)
        self.assertTrue(r2["depuis_cache"])
        self.assertEqual(r1["cle"], r2["cle"])
        ia.analyser(self.b.base, f, OFFRE + " Autre.", self.FICHE, self.FAITS, [])     # offre changée = nouvelle analyse
        self.assertEqual(f.appels, 2)

    def test_cout_estime(self):
        self.assertGreater(ia.estimer("claude-haiku-5-5", 100), 0)
        self.assertLess(ia.estimer("claude-haiku-5-5", 100), ia.estimer("claude-sonnet-5-5", 100))


class P4_CampagneIA(Fixture):
    def preparer(self):
        r = self.lancer(auto_campagne=True)
        cid = r["campagne_id"]
        alpha = self.b.base.q1("SELECT id FROM prospects WHERE entreprise = 'Plomberie Alpha'")["id"]
        m = self.b.base.q1("SELECT id FROM messages WHERE prospect_id = ?", (alpha,))
        redaction.changer_statut(self.b.base, m["id"], "valide")
        return cid, alpha

    def test_seuls_les_valides_sont_envoyes(self):
        cid, alpha = self.preparer()
        ok, exclus = campagne.eligibilite(self.b.base, self.b.cfg, campagne.obtenir(self.b.base, cid))
        self.assertEqual([p["id"] for p in ok], [alpha])
        self.assertTrue(any("pas encore validé" in p["raison"] for p in exclus))
        sim = campagne.simuler(self.b.base, self.b.cfg, cid)
        self.assertEqual({a["prospect_id"] for a in sim["actions"]}, {alpha})
        self.assertEqual(sim["resume"]["relances"], 1)

    def test_rendu_personnalise_avec_mentions(self):
        cid, alpha = self.preparer()
        a = campagne.apercu(self.b.base, self.b.cfg, cid, alpha, 1)
        self.assertIn("Plomberie Alpha", a["texte"])
        self.assertTrue(a["texte"].startswith("Bonjour,"))
        self.assertIn("/desinscription?t=", a["texte"])
        self.assertIn("Alertes Chantiers SAS", a["texte"])
        self.assertNotIn("{{", a["texte"] + a["html"])

    def test_envoi_reel_et_message_devalide(self):
        cid, alpha = self.preparer()
        c = campagne.obtenir(self.b.base, cid)
        campagne.materialiser(self.b.base, c)
        self.b.base.ex("UPDATE campagnes SET statut = 'en_cours', confirmee_le = '2026-12-14T08:00:00+00:00' WHERE id = ?", (cid,))
        m = self.b.base.q1("SELECT id FROM messages WHERE prospect_id = ?", (alpha,))
        redaction.changer_statut(self.b.base, m["id"], "rejete")          # retiré avant l'envoi
        self.assertIsNone(self.b.moteur.tick())
        self.assertEqual(self.b.base.q1("SELECT COUNT(*) AS n FROM envois")["n"], 0)
        self.assertEqual(campagne.obtenir(self.b.base, cid)["statut"], "terminee")   # plus rien de validé à envoyer
        redaction.changer_statut(self.b.base, m["id"], "valide")
        self.b.base.ex("UPDATE campagnes SET statut = 'en_cours' WHERE id = ?", (cid,))
        res = self.b.moteur.tick()
        self.assertEqual(res["statut"], "envoye")
        self.assertEqual(len(self.b.exp.envoyes), 1)
        dest, envoye = self.b.exp.envoyes[0]
        self.assertEqual(dest, "contact@plomberie-alpha.fr")
        self.assertIn("Plomberie Alpha", envoye.get_body(("plain",)).get_content())
        with self.assertRaises(ValueError):     # plus modifiable une fois parti
            redaction.modifier(self.b.base, m["id"], {"corps1": "autre"})

    def test_modifier_remet_a_valider(self):
        cid, alpha = self.preparer()
        m = self.b.base.q1("SELECT id FROM messages WHERE prospect_id = ?", (alpha,))
        r = redaction.modifier(self.b.base, m["id"], {"objet1": "Nouvel objet"})
        self.assertEqual(r["statut"], "en_attente")
        self.assertEqual(r["modifie"], 1)

    def test_suivi(self):
        cid, alpha = self.preparer()
        t = suivi.tableau(self.b.base)
        par_nom = {l["entreprise"]: l for l in t["lignes"]}
        self.assertEqual(par_nom["Plomberie Alpha"]["statut_libelle"], "Email généré")
        self.assertEqual(par_nom["Delta Plomberie"]["statut_libelle"], "En attente de validation")
        self.assertEqual(par_nom["Bravo Sanitaire"]["statut_libelle"], "Entreprise trouvée")
        self.assertEqual(par_nom["Plomberie Alpha"]["source"].endswith("/a/contact"), True)
        self.b.base.supprimer_email("contact@plomberie-alpha.fr", "desinscription")
        t = suivi.tableau(self.b.base, "desinscrit")
        self.assertEqual([l["entreprise"] for l in t["lignes"]], ["Plomberie Alpha"])


class P5_API(Fixture):
    def test_routes(self):
        import http.client
        from serveur import Application, demarrer
        b = self.b
        app = Application(b.cfg, b.base, b.moteur, b.journal, b.exp)
        app.options_pipeline = {"nav": self.nav, "source": SourceListe(self.candidats), "fournisseur": self.ia,
                                "verifier_mx": lambda d: True}
        admin, public = demarrer(app, 0, 0)
        port = admin.server_address[1]

        def appel(methode, chemin, corps=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            c.request(methode, chemin, json.dumps(corps) if corps is not None else None,
                      {"X-Jeton": app.jeton, "Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
            r = c.getresponse()
            data = json.loads(r.read() or b"{}")
            c.close()
            return r.status, data
        try:
            st, d = appel("POST", "/api/prospection", {"metiers": "plombier", "zone": "Voiron", "nombre": 5})
            self.assertEqual(st, 200, d)
            for t in list(pipeline._en_cours.values()):
                t.join(30)
            st, d = appel("GET", "/api/prospection")
            self.assertEqual(d["recherches"][0]["statut"], "terminee")
            st, d = appel("GET", "/api/messages?statut=en_attente")
            self.assertEqual(len(d["messages"]), 2)
            st, d = appel("POST", "/api/messages/valider-sans-avertissement", {})
            self.assertEqual(st, 200)
            st, d = appel("GET", "/api/suivi")
            self.assertEqual(st, 200)
            self.assertEqual(sum(d["compteurs"].values()), 4)
        finally:
            for s in (admin, public):
                s.shutdown()
                s.server_close()


if __name__ == "__main__":
    unittest.main()
