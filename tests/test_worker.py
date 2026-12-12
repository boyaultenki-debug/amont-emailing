"""Page de désinscription en ligne (Worker) : liens compatibles, comportement, synchronisation, garde-fou d'envoi."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import unittest
import urllib.error
from datetime import timedelta
from pathlib import Path

from aide import LUNDI_9H, Banc

from moteur import campagne, desinscription, synchro

WORKER = Path(__file__).resolve().parents[1] / "desinscription-worker" / "src" / "index.js"
SECRET = "s" * 40
JETON = "j" * 40

SCRIPT_NODE = r"""
import worker, { lireJeton } from %(url)s;
const [secret, jeton, falsifie, autreSecret] = JSON.parse(process.argv[1]);
const store = new Map();
const env = {
  SECRET_DESINSCRIPTION: secret, JETON_SYNCHRO: %(jeton)s, RAISON_SOCIALE: 'Amont',
  DESINSCRITS: {
    async get(k) { return store.has(k) ? store.get(k).v : null; },
    async put(k, v, o) { store.set(k, { v, m: o?.metadata }); },
    async list({ prefix }) { return { keys: [...store].filter(([k]) => k.startsWith(prefix)).map(([name, x]) => ({ name, metadata: x.m })), list_complete: true }; },
  },
};
const base = 'https://desinscription.exemple.fr';
const out = {};
out.ok = await lireJeton(secret, jeton);
out.falsifie = await lireJeton(secret, falsifie);
out.autreSecret = await lireJeton(autreSecret, jeton);
let r = await worker.fetch(new Request(`${base}/desinscription?t=${encodeURIComponent(jeton)}`), env);
out.get = { statut: r.status, bouton: (await r.text()).includes('Me désinscrire'), stockes: store.size };
r = await worker.fetch(new Request(`${base}/api/desinscrits`, { headers: { Authorization: 'Bearer mauvais' } }), env);
out.apiRefusee = r.status;
r = await worker.fetch(new Request(`${base}/desinscription?t=${encodeURIComponent(jeton)}`, { method: 'POST',
  headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: 'List-Unsubscribe=One-Click' }), env);
out.post = r.status;
r = await worker.fetch(new Request(`${base}/api/desinscrits`, { headers: { Authorization: `Bearer ${env.JETON_SYNCHRO}` } }), env);
out.liste = (await r.json()).desinscrits;
r = await worker.fetch(new Request(`${base}/desinscription?t=abc.def`, { method: 'POST' }), env);
out.invalide = r.status;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "Node.js absent")
class W1_Worker(unittest.TestCase):
    def test_liens_python_acceptes_par_le_worker(self):
        jeton = desinscription.jeton(SECRET, "Contact@Plomberie-Alpha.fr", 12)
        falsifie = desinscription.jeton(SECRET, "autre@exemple.fr", 12).split(".")[0] + "." + jeton.split(".")[1]
        script = SCRIPT_NODE % {"url": json.dumps(WORKER.as_uri()), "jeton": json.dumps(JETON)}
        r = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps([SECRET, jeton, falsifie, "x" * 40])],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["ok"], "contact@plomberie-alpha.fr")
        self.assertIsNone(out["falsifie"])
        self.assertIsNone(out["autreSecret"])
        self.assertEqual(out["get"], {"statut": 200, "bouton": True, "stockes": 0})    # un GET ne désinscrit pas
        self.assertEqual(out["apiRefusee"], 401)
        self.assertEqual(out["post"], 200)
        self.assertEqual([d["email"] for d in out["liste"]], ["contact@plomberie-alpha.fr"])
        self.assertIn("un clic", out["liste"][0]["source"])
        self.assertEqual(out["invalide"], 400)


class _Reponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class W2_Synchro(unittest.TestCase):
    def setUp(self):
        self.b = Banc(n=3, desinscription_mode="worker", desinscription_jeton_synchro=JETON)
        self.liste = [{"email": "contact1@artisan1.fr", "quand": "2026-12-14T07:00:00+00:00", "source": "lien dans l'email"}]
        self.panne = False
        self.requetes = []

    def tearDown(self):
        self.b.base.fermer()

    def ouvrir(self, req, timeout=0):
        self.requetes.append(req)
        if self.panne:
            raise urllib.error.URLError("hors ligne")
        return _Reponse(json.dumps({"desinscrits": self.liste}).encode())

    def test_synchronisation(self):
        r = synchro.synchroniser(self.b.base, self.b.cfg, LUNDI_9H, self.ouvrir)
        self.assertEqual(r, {"recus": 1, "nouveaux": 1})
        self.assertTrue(self.b.base.est_supprime("contact1@artisan1.fr"))
        self.assertEqual(self.requetes[0].get_header("Authorization"), f"Bearer {JETON}")
        self.assertTrue(self.requetes[0].full_url.endswith("/api/desinscrits"))
        self.assertEqual(synchro.synchroniser(self.b.base, self.b.cfg, LUNDI_9H, self.ouvrir)["nouveaux"], 0)

    def test_pas_d_envoi_sans_synchro_recente(self):
        b, h = self.b, self.b.horloge
        b.moteur.synchro = lambda now: synchro.a_jour(b.base, b.cfg, now, self.ouvrir)
        c = campagne.enregistrer(b.base, {"nom": "Essai"})
        campagne.materialiser(b.base, campagne.obtenir(b.base, c))
        b.base.ex("UPDATE campagnes SET statut = 'en_cours', confirmee_le = ? WHERE id = ?", (h().isoformat(), c))
        self.panne = True
        self.assertIsNone(b.moteur.tick())                    # jamais synchronisé : rien ne part
        self.assertEqual(len(b.exp.envoyes), 0)
        self.panne = False
        h.avancer(minutes=6)
        res = b.moteur.tick()                                  # synchro OK : contact1 désinscrit en ligne est exclu
        self.assertEqual(res["statut"], "envoye")
        self.assertNotEqual(b.exp.envoyes[0][0], "contact1@artisan1.fr")
        self.panne = True
        h.avancer(minutes=40)
        b.base.etat_set("prochain_envoi_apres", "")
        self.assertIsNone(b.moteur.tick())                    # synchro trop ancienne : arrêt des envois
        self.assertEqual(len(b.exp.envoyes), 1)

    def test_simulation_sans_appel_reseau(self):
        c = campagne.enregistrer(self.b.base, {"nom": "Sim"})
        campagne.simuler(self.b.base, self.b.cfg, c, now=LUNDI_9H)
        self.assertIsNone(self.b.base.etat_get("synchro_desinscription_essai"))

    def test_controle_bloquant_sans_jeton(self):
        from moteur import controles
        b = Banc(n=0, desinscription_mode="worker")
        problemes = controles.bloquants(controles.verifier(b.cfg, "reel", tester_smtp=False, verifier_dns=False))
        self.assertTrue(any("JETON_SYNCHRO" in x for x in problemes), problemes)


if __name__ == "__main__":
    unittest.main()
