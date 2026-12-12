"""Client HTTP de la collecte : poli, limité, et qui respecte les règles des sites.

- robots.txt lu et respecté pour chaque site (RFC 9309) ;
- une requête par seconde au maximum vers un même site ;
- délai d'attente, taille de page plafonnée, HTML uniquement ;
- aucune adresse privée ou locale (protection contre les redirections piégées) ;
- aucune tentative de contourner une protection (captcha, connexion, anti-robot) :
  une page refusée est simplement ignorée.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from .outils import depuis_iso, iso, maintenant

TAILLE_MAX = 1_500_000
DELAI_ATTENTE = 12


class PageRefusee(Exception):
    """La page ne peut pas (ou ne doit pas) être lue."""


def user_agent(cfg) -> str:
    """Nom générique du robot. Aucune donnée personnelle de l'utilisateur n'y figure."""
    ua = "ProspectionB2B-Robot/1.0 (+respecte robots.txt)"
    if getattr(cfg, "user_agent_contact", ""):
        ua = f"ProspectionB2B-Robot/1.0 (+{cfg.user_agent_contact})"
    return ua


def domaine(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def cle_site(url: str) -> str:
    """Identifiant d'un site pour le dédoublonnage (domaine sans « www. », port compris s'il est inhabituel)."""
    s = urlsplit(url)
    d = domaine(url)
    return f"{d}:{s.port}" if d and s.port not in (None, 80, 443) else d


def normaliser_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not url.lower().startswith(("http://", "https://")):
        url = "http://" + url
    s = urlsplit(url)
    if not s.hostname:
        return ""
    return url


def _adresse_publique(hote: str) -> bool:
    try:
        infos = socket.getaddrinfo(hote, None)
    except socket.gaierror:
        raise PageRefusee("domaine introuvable") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


class Navigateur:
    def __init__(self, cfg, base=None, autoriser_local: bool = False, horloge=time.monotonic, dormir=time.sleep):
        self.cfg = cfg
        self.base = base
        self.ua = user_agent(cfg)
        self.autoriser_local = autoriser_local     # uniquement pour les tests (sites servis en local)
        self.delai = max(0.0, float(getattr(cfg, "collecte_delai_s", 1.0)))
        self._horloge = horloge
        self._dormir = dormir
        self._dernier: dict = {}
        self._robots: dict = {}
        self._verrou = threading.Lock()
        self._verrous_hotes: dict = {}
        self.requetes = 0

    # ----------------------------------------------------------- sécurité
    def _verifier_cible(self, url: str) -> None:
        s = urlsplit(url)
        if s.scheme not in ("http", "https") or not s.hostname:
            raise PageRefusee("adresse non web")
        if s.port not in (None, 80, 443) and not self.autoriser_local:
            raise PageRefusee("port inhabituel")
        if not self.autoriser_local and not _adresse_publique(s.hostname):
            raise PageRefusee("adresse privée ou locale")

    def _verrou_hote(self, hote: str) -> threading.Lock:
        with self._verrou:
            return self._verrous_hotes.setdefault(hote, threading.Lock())

    def _politesse(self, hote: str) -> None:
        """Au plus une requête par `delai` secondes vers le même hôte."""
        dernier = self._dernier.get(hote)
        if dernier is not None:
            attente = self.delai - (self._horloge() - dernier)
            if attente > 0:
                self._dormir(attente)
        self._dernier[hote] = self._horloge()

    # ------------------------------------------------------------- requête
    def _ouvrir(self, url: str, accepter: tuple = ("text/html", "application/xhtml")):
        self._verifier_cible(url)
        nav = self

        class Redirection(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                nav._verifier_cible(newurl)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        opener = urllib.request.build_opener(Redirection)
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                                                   "Accept-Language": "fr-FR,fr;q=0.9"})
        hote = urlsplit(url).hostname
        with self._verrou_hote(hote):
            self._politesse(hote)
            self.requetes += 1
            try:
                rep = opener.open(req, timeout=DELAI_ATTENTE)
            except urllib.error.HTTPError as e:
                return e.code, url, "", ""
            except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
                raise PageRefusee(f"site injoignable ({getattr(e, 'reason', e)})") from None
            with rep:
                type_ = (rep.headers.get("Content-Type") or "").lower()
                if accepter and not any(a in type_ for a in accepter):
                    return rep.status, rep.geturl(), "", type_
                brut = rep.read(TAILLE_MAX + 1)[:TAILLE_MAX]
                charset = rep.headers.get_content_charset() or "utf-8"
                try:
                    texte = brut.decode(charset, "replace")
                except LookupError:
                    texte = brut.decode("utf-8", "replace")
                return rep.status, rep.geturl(), texte, type_

    # --------------------------------------------------------- robots.txt
    def autorise(self, url: str) -> bool:
        s = urlsplit(url)
        racine = f"{s.scheme}://{s.netloc}"
        rp = self._robots.get(racine)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                code, _, texte, _ = self._ouvrir(racine + "/robots.txt", accepter=())
            except PageRefusee:
                code, texte = 0, ""
            if code == 200:
                rp.parse(texte.splitlines())
            elif 400 <= code < 500:
                rp.parse([])                      # pas de robots.txt : tout est permis
            else:
                rp.parse(["User-agent: *", "Disallow: /"])   # serveur en erreur : on s'abstient
            self._robots[racine] = rp
        return rp.can_fetch(self.ua, url)

    # -------------------------------------------------------------- cache
    def _cache_lire(self, url: str):
        if not self.base:
            return None
        r = self.base.q1("SELECT * FROM cache_pages WHERE url = ?", (url,))
        if not r:
            return None
        if depuis_iso(r["recupere_le"]) < maintenant() - timedelta(days=self.cfg.collecte_cache_jours):
            return None
        return r["statut"], json.loads(r["donnees"])

    def _cache_ecrire(self, url: str, statut: int, donnees: dict) -> None:
        if self.base:
            self.base.ex("INSERT INTO cache_pages (url, statut, donnees, recupere_le) VALUES (?, ?, ?, ?) "
                         "ON CONFLICT (url) DO UPDATE SET statut = excluded.statut, donnees = excluded.donnees, recupere_le = excluded.recupere_le",
                         (url, statut, json.dumps(donnees, ensure_ascii=False), iso(maintenant())))

    def page(self, url: str, analyser) -> tuple:
        """Renvoie (statut, faits extraits de la page). `analyser(html, url_finale)` transforme le HTML en faits ;
        seuls ces faits sont gardés en cache, jamais la page entière."""
        en_cache = self._cache_lire(url)
        if en_cache:
            return en_cache
        if not self.autorise(url):
            raise PageRefusee("interdit par robots.txt")
        statut, finale, html, _ = self._ouvrir(url)
        faits = analyser(html, finale) if html else {}
        faits["url_finale"] = finale
        self._cache_ecrire(url, statut, faits)
        return statut, faits

    # ---------------------------------------------------------- API JSON
    def json(self, url: str, donnees: bytes | None = None, entetes: dict | None = None, delai: int = 90):
        """Appel d'une API publique (geo.api.gouv.fr, Overpass, Apify)."""
        req = urllib.request.Request(url, data=donnees, headers={"User-Agent": self.ua, "Accept": "application/json", **(entetes or {})})
        hote = urlsplit(url).hostname
        with self._verrou_hote(hote):
            self._politesse(hote)
            self.requetes += 1
            try:
                with urllib.request.urlopen(req, timeout=delai) as rep:
                    return json.loads(rep.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read(300).decode("utf-8", "replace")
                raise RuntimeError(f"{hote} : erreur {e.code} {detail}".strip()) from None
            except (urllib.error.URLError, socket.timeout, OSError) as e:
                raise RuntimeError(f"{hote} injoignable ({getattr(e, 'reason', e)})") from None


def absolue(base_url: str, lien: str) -> str:
    return urljoin(base_url, lien.strip())
