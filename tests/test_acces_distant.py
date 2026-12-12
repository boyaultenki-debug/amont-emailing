"""Accès à l'interface depuis Internet (tunnel) : refusé sans mot de passe, session après connexion."""
from __future__ import annotations

import http.client
import re
import sys
import unittest
from pathlib import Path

from aide import Banc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

MDP = "mot-de-passe-de-test-solide"
HOTE = "exemple-test.trycloudflare.com"


class D1_AccesDistant(unittest.TestCase):
    def demarrer(self, **cfg):
        from serveur import Application, demarrer
        self.b = Banc(n=1, **cfg)
        self.app = Application(self.b.cfg, self.b.base, self.b.moteur, self.b.journal, self.b.exp)
        self.admin, self.public = demarrer(self.app, port_admin=0, port_public=0)
        self.port = self.admin.server_address[1]

    def tearDown(self):
        for s in (self.admin, self.public):
            s.shutdown()
            s.server_close()
        self.b.base.fermer()

    def req(self, methode, chemin, corps=None, entetes=None, hote=HOTE):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(methode, chemin, body=corps, headers={"Host": hote, **(entetes or {})})
        r = c.getresponse()
        try:
            return r.status, dict(r.getheaders()), r.read().decode()
        finally:
            c.close()

    def test_sans_mot_de_passe_configure_hote_public_refuse(self):
        self.demarrer()
        self.assertEqual(self.req("GET", "/")[0], 403)
        self.assertEqual(self.req("GET", "/", hote=f"127.0.0.1:{self.port}")[0], 200)   # local inchangé

    def test_mot_de_passe_trop_court_refuse(self):
        self.demarrer(admin_mot_de_passe="court")
        self.assertEqual(self.req("GET", "/")[0], 403)

    def test_connexion_puis_session(self):
        self.demarrer(admin_mot_de_passe=MDP)
        statut, _, page = self.req("GET", "/")
        self.assertEqual(statut, 200)
        self.assertIn("Mot de passe", page)
        self.assertNotIn(self.app.jeton, page)                                   # le jeton d'API ne fuit pas
        self.assertEqual(self.req("GET", "/api/etat", entetes={"X-Jeton": self.app.jeton})[0], 401)
        self.assertEqual(self.req("GET", "/", hote="attaquant.exemple.com")[0], 403)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.req("POST", "/connexion", "mdp=faux", form)[0], 401)
        statut, entetes, _ = self.req("POST", "/connexion", f"mdp={MDP}", form)
        self.assertEqual(statut, 303)
        cookie = entetes["Set-Cookie"]
        for attr in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(attr, cookie)
        session = {"Cookie": re.match(r"(session=[^;]+)", cookie).group(1)}
        statut, _, page = self.req("GET", "/", entetes=session)
        self.assertEqual(statut, 200)
        self.assertIn(self.app.jeton, page)
        self.assertEqual(self.req("GET", "/api/etat", entetes={**session, "X-Jeton": self.app.jeton})[0], 200)
        self.assertEqual(self.req("GET", "/api/etat", entetes={"Cookie": "session=inventee", "X-Jeton": self.app.jeton})[0], 401)

    def test_blocage_force_brute(self):
        self.demarrer(admin_mot_de_passe=MDP)
        self.app.echecs = [__import__("time").monotonic()] * 10
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.req("POST", "/connexion", f"mdp={MDP}", form)[0], 429)


if __name__ == "__main__":
    unittest.main()
