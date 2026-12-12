"""Deux serveurs HTTP (bibliothèque standard) :

- ADMIN (127.0.0.1:8765) : l'interface web et son API. Écoute uniquement en local,
  exige un jeton dans chaque requête d'API et vérifie l'en-tête Host.
- PUBLIC (127.0.0.1:8766) : uniquement la page de désinscription. C'est le seul
  port à exposer sur Internet (via un tunnel ou un reverse proxy HTTPS).
"""
from __future__ import annotations

import html
import json
import re
import secrets
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from moteur import boite, campagne, controles, desinscription, ia, pipeline, prospects, redaction, sources, suivi
from moteur.outils import email_valide, iso, maintenant, normaliser_email

STATIQUE = Path(__file__).resolve().parent / "static"
FICHIERS = {"app.js": "text/javascript; charset=utf-8", "style.css": "text/css; charset=utf-8"}
TAILLE_MAX = 10 * 1024 * 1024


class Application:
    def __init__(self, cfg, base, moteur, journal, expediteur):
        self.cfg = cfg
        self.base = base
        self.moteur = moteur
        self.journal = journal
        self.expediteur = expediteur
        self.jeton = secrets.token_urlsafe(24)
        self.options_pipeline: dict = {}     # injection pour les tests (navigateur, source, IA factice)

    def problemes_reel(self) -> list:
        return controles.bloquants(controles.verifier(self.cfg, "reel", self.expediteur))


# ============================================================== API ADMIN
ROUTES = []


def route(methode, motif):
    def deco(fn):
        ROUTES.append((methode, re.compile("^" + motif + "$"), fn))
        return fn
    return deco


@route("GET", "/api/etat")
def _etat(app, m, corps, qs):
    now = maintenant()
    mo = app.moteur
    b = app.base
    apres = b.etat_get("prochain_envoi_apres")
    return {
        "config": app.cfg.publique(),
        "quota": {"utilises": mo.envois_du_jour(now), "total": app.cfg.quota_jour},
        "fenetre_ouverte": mo.dans_fenetre(now),
        "prochaine_ouverture": iso(mo.prochaine_ouverture(now)),
        "prochain_envoi_apres": apres,
        "campagnes": campagne.lister(b),
        "compteurs": {
            "prospects": b.q1("SELECT COUNT(*) AS n FROM prospects")["n"],
            "avec_email": b.q1("SELECT COUNT(*) AS n FROM prospects WHERE email <> ''")["n"],
            "repondu": b.q1("SELECT COUNT(*) AS n FROM prospects WHERE statut = 'repondu'")["n"],
            "suppression": b.q1("SELECT COUNT(*) AS n FROM suppression")["n"],
            "envoyes": b.q1("SELECT COUNT(*) AS n FROM envois WHERE mode = 'reel' AND statut = 'envoye'")["n"],
            "incertains": b.q1("SELECT COUNT(*) AS n FROM envois WHERE statut = 'incertain'")["n"],
        },
        "evenements": b.q("""SELECT ev.*, c.nom AS campagne FROM evenements ev LEFT JOIN campagnes c ON c.id = ev.campagne_id
                              ORDER BY ev.id DESC LIMIT 40"""),
        "maintenant": iso(now),
    }


@route("GET", "/api/prospects")
def _prospects(app, m, corps, qs):
    return {"prospects": prospects.lister(app.base)}


@route("POST", "/api/prospects/import")
def _import(app, m, corps, qs):
    return prospects.importer_csv(app.base, corps.get("csv") or "")


@route("POST", r"/api/prospects/(\d+)")
def _modifier_prospect(app, m, corps, qs):
    return {"prospect": prospects.modifier(app.base, int(m.group(1)), corps)}


@route("POST", r"/api/prospects/(\d+)/statut")
def _statut_prospect(app, m, corps, qs):
    statut = corps.get("statut")
    if statut not in ("actif", "repondu"):
        raise ValueError("Statut autorisé : actif ou repondu.")
    prospects.changer_statut(app.base, int(m.group(1)), statut, "marqué à la main" if statut == "repondu" else "")
    return {"ok": True}


@route("GET", "/api/suppression")
def _suppression(app, m, corps, qs):
    return {"liste": app.base.q("SELECT * FROM suppression ORDER BY cree_le DESC")}


@route("POST", "/api/suppression")
def _ajouter_suppression(app, m, corps, qs):
    e = normaliser_email(corps.get("email", ""))
    if not email_valide(e):
        raise ValueError("Adresse invalide.")
    app.base.supprimer_email(e, "manuel", corps.get("source") or "ajout manuel")
    app.base.evenement(f"{e} ajouté à la liste de suppression", "info")
    return {"ok": True}


@route("GET", "/api/campagnes/modele")
def _modele(app, m, corps, qs):
    metiers = [r["metier"] for r in app.base.q("SELECT DISTINCT metier FROM prospects WHERE metier <> '' ORDER BY metier")]
    villes = [r["ville"] for r in app.base.q("SELECT DISTINCT ville FROM prospects WHERE ville <> '' ORDER BY ville")]
    recherches = [{"id": r["id"], "libelle": f"#{r['id']} · {', '.join(r['criteres'].get('metiers', []))} · "
                                           f"{r['progression'].get('zone') or r['criteres'].get('zone', '')}"}
                  for r in pipeline.lister(app.base)]
    return {"modele": campagne.MODELE, "modele_ia": campagne.MODELE_IA, "metiers": metiers, "villes": villes, "recherches": recherches}


@route("POST", "/api/campagnes")
def _creer(app, m, corps, qs):
    return {"id": campagne.enregistrer(app.base, corps)}


@route("GET", r"/api/campagnes/(\d+)")
def _detail(app, m, corps, qs):
    return campagne.detail(app.base, app.cfg, app.moteur, int(m.group(1)))


@route("POST", r"/api/campagnes/(\d+)")
def _maj(app, m, corps, qs):
    return {"id": campagne.enregistrer(app.base, corps, int(m.group(1)))}


@route("POST", r"/api/campagnes/(\d+)/supprimer")
def _supprimer(app, m, corps, qs):
    campagne.supprimer(app.base, int(m.group(1)))
    return {"ok": True}


@route("POST", r"/api/campagnes/(\d+)/apercu")
def _apercu(app, m, corps, qs):
    return campagne.apercu(app.base, app.cfg, int(m.group(1)), int(corps.get("prospect_id") or 0), int(corps.get("etape") or 1))


@route("POST", r"/api/campagnes/(\d+)/simuler")
def _simuler(app, m, corps, qs):
    return campagne.simuler(app.base, app.cfg, int(m.group(1)))


@route("POST", r"/api/campagnes/(\d+)/tester")
def _tester(app, m, corps, qs):
    problemes = controles.bloquants(controles.verifier(app.cfg, "test", tester_smtp=False))
    if problemes:
        raise ValueError("Mode test impossible :\n• " + "\n• ".join(problemes))
    return {"resultats": campagne.tester(app.base, app.cfg, app.moteur, int(m.group(1)), int(corps.get("nb") or 1)),
            "destinataire": app.cfg.email_test}


@route("POST", r"/api/campagnes/(\d+)/programmer")
def _programmer(app, m, corps, qs):
    return campagne.programmer(app.base, app.cfg, int(m.group(1)), corps.get("quand"), corps.get("confirmation"),
                               verifier=app.problemes_reel)


@route("POST", r"/api/campagnes/(\d+)/(pause|reprendre|annuler)")
def _changer(app, m, corps, qs):
    c = campagne.changer(app.base, int(m.group(1)), m.group(2), corps.get("confirmation", ""), verifier=app.problemes_reel)
    return {"statut": c["statut"]}


@route("GET", "/api/controles")
def _controles(app, m, corps, qs):
    mode = (qs.get("mode") or ["reel"])[0]
    return {"controles": controles.verifier(app.cfg, mode, app.expediteur, tester_smtp=(qs.get("smtp") or ["0"])[0] == "1")}


@route("POST", "/api/boite/relever")
def _relever(app, m, corps, qs):
    if not app.cfg.imap_hote:
        raise ValueError("IMAP non configuré (IMAP_HOTE…).")
    return {"resultat": boite.relever(app.base, app.cfg, maintenant())}


@route("GET", "/api/journal")
def _journal(app, m, corps, qs):
    return {"lignes": app.journal.lire(500)}


# --------------------------------------------------- prospection automatique
@route("GET", "/api/prospection")
def _prospection(app, m, corps, qs):
    cfg = app.cfg
    return {
        "recherches": pipeline.lister(app.base),
        "metiers": sources.metiers_connus(),
        "offre": cfg.offre_description,
        "source": cfg.recherche_source,
        "apify": bool(cfg.apify_token),
        "ia": {"fournisseur": cfg.ia_fournisseur, "modele": cfg.ia_modele, "budget_usd": cfg.ia_budget_usd,
               "cout_estime_par_entreprise": ia.estimer(cfg.ia_modele, 1) if cfg.ia_fournisseur == "anthropic" else 0.0},
        "auto_validation": cfg.auto_validation,
        "confiance_min": cfg.email_confiance_min,
    }


@route("POST", "/api/prospection")
def _lancer_prospection(app, m, corps, qs):
    return {"id": pipeline.demarrer(app.base, app.cfg, corps, **app.options_pipeline)}


@route("POST", "/api/prospection/simuler")
def _simuler_prospection(app, m, corps, qs):
    opts = {k: v for k, v in app.options_pipeline.items() if k in ("nav", "source", "verifier_mx")}
    return pipeline.simuler(app.base, app.cfg, corps, **opts)


@route("POST", r"/api/prospection/(\d+)/annuler")
def _annuler_prospection(app, m, corps, qs):
    pipeline.annuler(app.base, int(m.group(1)))
    return {"ok": True}


@route("GET", "/api/messages")
def _messages(app, m, corps, qs):
    rid = (qs.get("recherche") or [""])[0]
    return {"messages": redaction.lister(app.base, (qs.get("statut") or [""])[0], int(rid) if rid else None)}


@route("POST", r"/api/messages/(\d+)")
def _modifier_message(app, m, corps, qs):
    return {"message": redaction.modifier(app.base, int(m.group(1)), corps)}


@route("POST", r"/api/messages/(\d+)/(valider|rejeter|attente)")
def _statut_message(app, m, corps, qs):
    statut = {"valider": "valide", "rejeter": "rejete", "attente": "en_attente"}[m.group(2)]
    return {"message": redaction.changer_statut(app.base, int(m.group(1)), statut)}


@route("POST", "/api/messages/valider-sans-avertissement")
def _valider_lot(app, m, corps, qs):
    n = 0
    for msg in redaction.lister(app.base, "en_attente"):
        if not msg["avertissements"] and not msg["supprime"] and msg["email"]:
            redaction.changer_statut(app.base, msg["id"], "valide")
            n += 1
    return {"valides": n}


@route("POST", r"/api/prospects/(\d+)/regenerer")
def _regenerer(app, m, corps, qs):
    f = app.options_pipeline.get("fournisseur")
    return pipeline.regenerer(app.base, app.cfg, int(m.group(1)), corps.get("offre", ""), fournisseur=f)


@route("GET", "/api/suivi")
def _suivi(app, m, corps, qs):
    rid = (qs.get("recherche") or [""])[0]
    return suivi.tableau(app.base, (qs.get("statut") or [""])[0], int(rid) if rid else None)


@route("GET", r"/api/prospects/(\d+)/emails")
def _emails_trouves(app, m, corps, qs):
    return {"emails": app.base.q("SELECT * FROM emails_trouves WHERE prospect_id = ? ORDER BY confiance DESC", (int(m.group(1)),))}


class Admin(BaseHTTPRequestHandler):
    server_version = "EmailingB2B"

    def log_message(self, *args):
        pass

    @property
    def app(self) -> Application:
        return self.server.app

    def _envoyer(self, code, corps: bytes, type_, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corps)

    def _json(self, code, obj):
        self._envoyer(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def _hote_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _traiter(self, methode):
        if not self._hote_ok():
            return self._envoyer(403, "Hôte refusé".encode(), "text/plain; charset=utf-8")
        url = urlsplit(self.path)
        chemin = url.path
        if methode == "GET" and chemin == "/":
            page = (STATIQUE / "index.html").read_text(encoding="utf-8").replace("__JETON__", self.app.jeton)
            return self._envoyer(200, page.encode(), "text/html; charset=utf-8",
                                 {"Content-Security-Policy": "default-src 'self'; frame-src 'self' data:; img-src 'self' data:; "
                                                             "style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'none'; form-action 'none'"})
        if methode == "GET" and chemin.startswith("/static/"):
            nom = chemin[len("/static/"):]
            if nom not in FICHIERS:
                return self._envoyer(404, b"", "text/plain")
            return self._envoyer(200, (STATIQUE / nom).read_bytes(), FICHIERS[nom])
        qs = parse_qs(url.query)
        if methode == "GET" and chemin == "/api/journal.csv":
            if not secrets.compare_digest((qs.get("jeton") or [""])[0], self.app.jeton):
                return self._json(401, {"erreur": "Jeton manquant"})
            chemin_csv = self.app.journal.chemin
            data = chemin_csv.read_bytes() if chemin_csv and chemin_csv.exists() else b""
            return self._envoyer(200, data, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="sent_log.csv"'})
        if not chemin.startswith("/api/"):
            return self._envoyer(404, "Introuvable".encode(), "text/plain; charset=utf-8")
        if not secrets.compare_digest(self.headers.get("X-Jeton", ""), self.app.jeton):
            return self._json(401, {"erreur": "Jeton invalide : rechargez la page."})
        corps = {}
        if methode == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if n > TAILLE_MAX:
                return self._json(413, {"erreur": "Fichier trop volumineux."})
            try:
                corps = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"erreur": "JSON invalide."})
        for meth, motif, fn in ROUTES:
            m = motif.match(chemin)
            if meth == methode and m:
                try:
                    return self._json(200, fn(self.app, m, corps, qs))
                except ValueError as e:
                    return self._json(400, {"erreur": str(e)})
                except Exception as e:      # noqa: BLE001
                    traceback.print_exc()
                    return self._json(500, {"erreur": f"Erreur interne : {e}"})
        return self._json(404, {"erreur": "Route inconnue."})

    def do_GET(self):
        self._traiter("GET")

    def do_POST(self):
        self._traiter("POST")


# ========================================================= PAGE PUBLIQUE
def page_publique(titre: str, contenu: str, raison_sociale: str = "") -> bytes:
    pied = f"<p class='pied'>{html.escape(raison_sociale)}</p>" if raison_sociale else ""
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>{html.escape(titre)}</title>
<style>
body{{margin:0;background:#f4f4f2;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f1f1f}}
main{{max-width:480px;margin:12vh auto;background:#fff;border-radius:10px;padding:32px 28px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
h1{{font-size:22px;margin:0 0 12px}} p{{line-height:1.55;margin:0 0 16px}}
button{{background:#C2451F;color:#fff;border:0;border-radius:6px;padding:12px 22px;font-size:16px;font-weight:600;cursor:pointer}}
.pied{{color:#6b6b6b;font-size:13px;margin:24px 0 0}}
</style></head><body><main><h1>{html.escape(titre)}</h1>{contenu}{pied}</main></body></html>""".encode()


class Public(BaseHTTPRequestHandler):
    server_version = "Desinscription"

    def log_message(self, *args):
        pass

    @property
    def app(self) -> Application:
        return self.server.app

    def _page(self, code, titre, contenu):
        corps = page_publique(titre, contenu, self.app.cfg.societe_raison_sociale)
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/sante":
            return self._page(200, "OK", "")
        if url.path != "/desinscription":
            return self._page(404, "Page introuvable", "")
        t = (parse_qs(url.query).get("t") or [""])[0]
        lu = desinscription.lire_jeton(self.app.cfg.secret_desinscription, t)
        if not lu:
            return self._page(400, "Lien invalide", "<p>Ce lien de désinscription est incomplet ou abîmé. "
                                                    "Répondez simplement « STOP » à notre email : nous vous retirerons de notre liste.</p>")
        email = html.escape(lu[1])
        if self.app.base.est_supprime(lu[1]):
            return self._page(200, "Vous êtes déjà désinscrit", f"<p>L'adresse <strong>{email}</strong> ne recevra plus aucun message de notre part.</p>")
        self._page(200, "Ne plus recevoir nos messages",
                   f"<p>Confirmez que l'adresse <strong>{email}</strong> ne doit plus recevoir aucun email de notre part.</p>"
                   f"<form method='post' action='/desinscription?t={html.escape(t, quote=True)}'>"
                   f"<button type='submit'>Me désinscrire</button></form>")

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path != "/desinscription":
            return self._page(404, "Page introuvable", "")
        n = min(int(self.headers.get("Content-Length") or 0), 10000)
        donnees = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        t = (parse_qs(url.query).get("t") or donnees.get("t") or [""])[0]
        unclic = "List-Unsubscribe" in donnees      # RFC 8058 : bouton « Se désabonner » de Gmail / Yahoo
        email = desinscription.desinscrire(self.app.base, self.app.cfg.secret_desinscription, t,
                                           "un clic (client mail)" if unclic else "lien dans l'email")
        if not email:
            return self._page(400, "Lien invalide", "<p>Répondez « STOP » à notre email : nous vous retirerons de notre liste.</p>")
        self._page(200, "C'est fait", f"<p>L'adresse <strong>{html.escape(email)}</strong> ne recevra plus aucun message de notre part. "
                                      "Toutes nos excuses pour le dérangement.</p>")


# ================================================================ LANCEMENT
def creer_serveurs(app: Application, port_admin=None, port_public=None):
    admin = ThreadingHTTPServer(("127.0.0.1", app.cfg.port_admin if port_admin is None else port_admin), Admin)
    admin.app = app
    public = ThreadingHTTPServer((app.cfg.hote_desinscription, app.cfg.port_desinscription if port_public is None else port_public), Public)
    public.app = app
    return admin, public


def demarrer(app: Application, port_admin=None, port_public=None):
    admin, public = creer_serveurs(app, port_admin, port_public)
    for s in (admin, public):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    return admin, public
