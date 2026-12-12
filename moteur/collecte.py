"""Visite du site d'une entreprise : faits objectifs + adresses email publiées.

Seuls des faits MESURABLES sont relevés (https, balise viewport, année du copyright,
CMS déclaré, formulaire, téléphone cliquable…), avec la page où ils ont été vus.
L'IA ne reçoit que ces faits : elle ne peut pas « inventer » un défaut qui n'y figure pas.

Emails : seules les adresses écrites en clair sur le site (lien mailto ou texte) sont retenues.
Rien n'est deviné (pas de contact@domaine supposé), rien n'est « décodé » : une adresse
masquée volontairement par le site reste masquée.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

from . import dns
from .outils import email_valide, normaliser_email, sans_accents
from .web import PageRefusee, absolue, domaine, normaliser_url

EMAIL_TEXTE = re.compile(r"(?<![\w.+-])[a-zA-Z0-9][a-zA-Z0-9._%+-]{0,63}@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,24}(?![\w-])")
ANNEE = re.compile(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d{2})", re.I)
PAGES_UTILES = [
    ("contact", re.compile(r"contact|nous[-_ ]?joindre|devis", re.I)),
    ("mentions", re.compile(r"mentions?[-_ ]?l[ée]gales?|legal|impressum", re.I)),
    ("a_propos", re.compile(r"a[-_ ]?propos|qui[-_ ]?sommes|about|l[-_ ]?entreprise|notre[-_ ]?(soci|histoire|equipe)|presentation", re.I)),
    ("services", re.compile(r"prestations?|services?|nos[-_ ]?metiers|realisations?", re.I)),
]
RESEAUX = {"facebook.com": "Facebook", "instagram.com": "Instagram", "linkedin.com": "LinkedIn",
           "youtube.com": "YouTube", "tiktok.com": "TikTok", "x.com": "X", "twitter.com": "X", "pinterest.": "Pinterest"}
WEBMAILS = {"gmail.com", "googlemail.com", "orange.fr", "wanadoo.fr", "free.fr", "sfr.fr", "neuf.fr", "laposte.net",
            "hotmail.com", "hotmail.fr", "outlook.com", "outlook.fr", "live.fr", "live.com", "yahoo.fr", "yahoo.com",
            "icloud.com", "me.com", "bbox.fr", "aol.com", "aliceadsl.fr", "club-internet.fr", "numericable.fr", "gmx.fr", "msn.com"}
GENERIQUES = {"contact", "info", "infos", "accueil", "bonjour", "hello", "devis", "commercial", "secretariat", "administration",
              "agence", "atelier", "entreprise", "societe", "bureau", "office", "direction", "service", "mail", "sav", "compta"}
EXCLUS_LOCAL = re.compile(r"^(no-?reply|ne-?pas-?repondre|donotreply|mailer-daemon|postmaster|abuse|webmaster|privacy|rgpd|dpo|cnil|example|exemple|test|nom|votre|your|email)$", re.I)
EXCLUS_DOMAINE = re.compile(r"(sentry|wixpress|example\.|exemple\.|domain\.|domaine\.|votre-?site|your-?site|godaddy|ovh\.net|o2switch|ionos|jimdo|sitew)", re.I)
EXTENSIONS_FICHIER = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")


# ------------------------------------------------------------ lecture HTML
class _Lecteur(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.titre = ""
        self.meta: dict = {}
        self.liens: list = []          # (href, texte)
        self.formulaires = 0
        self.champs_formulaire = 0
        self.images = 0
        self.texte: list = []
        self._ignorer = 0
        self._dans_titre = False
        self._lien = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._ignorer += 1
        elif tag == "title":
            self._dans_titre = True
        elif tag == "meta":
            cle = (a.get("name") or a.get("property") or "").lower()
            if cle:
                self.meta[cle] = a.get("content", "")
        elif tag == "a":
            self._lien = [a.get("href", ""), ""]
        elif tag == "form":
            self.formulaires += 1
        elif tag in ("input", "textarea", "select"):
            if a.get("type", "").lower() not in ("hidden", "submit", "button"):
                self.champs_formulaire += 1
        elif tag == "img":
            self.images += 1
        if tag in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "section", "td", "tr", "footer", "header"):
            self.texte.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._ignorer = max(0, self._ignorer - 1)
        elif tag == "title":
            self._dans_titre = False
        elif tag == "a" and self._lien is not None:
            self.liens.append((self._lien[0], " ".join(self._lien[1].split())))
            self._lien = None

    def handle_data(self, data):
        if self._ignorer:
            return
        if self._dans_titre:
            self.titre += data
            return
        if self._lien is not None:
            self._lien[1] += data
        self.texte.append(data)


def _texte_propre(morceaux: list) -> str:
    t = "".join(morceaux)
    lignes = [" ".join(l.split()) for l in t.split("\n")]
    return "\n".join(l for l in lignes if l)


def analyser_page(html: str, url: str) -> dict:
    """Faits d'une page HTML (aucun jugement : uniquement ce qui est présent ou absent)."""
    lec = _Lecteur()
    try:
        lec.feed(html)
        lec.close()
    except Exception:       # noqa: BLE001 - HTML cassé : on garde ce qui a été lu
        pass
    texte = _texte_propre(lec.texte)
    hote = domaine(url)
    liens_internes, emails, tels, reseaux = [], [], set(), set()
    for href, libelle in lec.liens:
        h = href.strip()
        hl = h.lower()
        if hl.startswith("mailto:"):
            adr = normaliser_email(unquote(h[7:].split("?")[0]))
            if adr:
                emails.append({"email": adr, "via": "lien mailto"})
        elif hl.startswith("tel:"):
            tels.add(h[4:].strip())
        elif hl.startswith(("http://", "https://", "/")) or not re.match(r"^[a-z]+:", hl):
            cible = absolue(url, h).split("#")[0]
            d = domaine(cible)
            if d == hote:
                liens_internes.append((cible, libelle))
            else:
                for motif, nom in RESEAUX.items():
                    if motif in d:
                        reseaux.add(nom)
    for m in EMAIL_TEXTE.finditer(texte):
        emails.append({"email": normaliser_email(m.group(0)), "via": "texte de la page"})
    annees = [int(a) for a in ANNEE.findall(html)]
    return {
        "url": url,
        "https": url.lower().startswith("https://"),
        "titre": " ".join(lec.titre.split())[:200],
        "description": " ".join(lec.meta.get("description", "").split())[:300],
        "viewport": "viewport" in lec.meta,
        "generateur": lec.meta.get("generator", "")[:80],
        "annee_copyright": max(annees) if annees else None,
        "formulaire": lec.formulaires > 0 and lec.champs_formulaire >= 2,
        "tel_cliquable": bool(tels),
        "reseaux": sorted(reseaux),
        "nb_mots": len(texte.split()),
        "nb_images": lec.images,
        "texte": texte[:4000],
        "emails": emails,
        "liens_internes": liens_internes[:300],
    }


# --------------------------------------------------------- choix des pages
def pages_a_visiter(accueil: dict, maxi: int) -> list:
    """Pages contact / mentions légales / à propos / prestations, d'après les liens de l'accueil."""
    choisies, vues = [], {accueil.get("url_finale") or accueil["url"]}
    for type_, motif in PAGES_UTILES:
        for url, libelle in accueil.get("liens_internes", []):
            chemin = urlsplit(url).path
            if url in vues or chemin.lower().endswith((".pdf",) + EXTENSIONS_FICHIER):
                continue
            if motif.search(chemin) or motif.search(sans_accents(libelle)):
                choisies.append((type_, url))
                vues.add(url)
                break
        if len(choisies) >= maxi - 1:
            break
    return choisies


# ------------------------------------------------------------- fiabilité
def evaluer_email(email: str, site_dom: str, via: str, type_page: str, verifier_mx=dns.domaine_recoit_mail) -> tuple:
    """Renvoie (score 0-100, notes). 0 = adresse écartée."""
    email = normaliser_email(email)
    notes = []
    if not email_valide(email):
        return 0, ["format invalide"]
    local, dom = email.rsplit("@", 1)
    if local.endswith(EXTENSIONS_FICHIER) or dom.endswith(EXTENSIONS_FICHIER) or re.search(r"@\d+x\.", email):
        return 0, ["nom de fichier, pas une adresse"]
    if EXCLUS_LOCAL.match(local) or EXCLUS_DOMAINE.search(dom):
        return 0, ["adresse technique ou d'exemple"]
    score = 40
    if via == "OpenStreetMap":
        score = 55
        notes.append("publiée dans OpenStreetMap")
    meme_domaine = bool(site_dom) and (dom == site_dom or dom.endswith("." + site_dom))
    generique = local.split(".")[0].split("-")[0] in GENERIQUES
    nominative = bool(re.fullmatch(r"[a-z]+[._-][a-z]+", local)) and not generique
    if meme_domaine:
        score += 25
        notes.append("même domaine que le site")
    elif dom in WEBMAILS:
        score += 10
        notes.append("messagerie grand public")
    else:
        score -= 25
        notes.append("domaine différent du site (agence web ?)")
    if via == "lien mailto":
        score += 10
    if type_page in ("contact", "mentions"):
        score += 10
        notes.append(f"page {'contact' if type_page == 'contact' else 'mentions légales'}")
    if generique:
        score += 10
        notes.append("adresse générique de l'entreprise")
    elif nominative:
        score -= 10
        notes.append("adresse nominative : à n'utiliser que pour son activité professionnelle")
    if verifier_mx:
        mx = verifier_mx(dom)
        if mx is False:
            return 0, notes + ["le domaine ne reçoit pas d'email"]
        if mx:
            score += 5
    return max(0, min(100, score)), notes


@dataclass
class Collecte:
    site: str = ""
    accessible: bool = False
    erreur: str = ""
    pages: list = field(default_factory=list)       # faits par page (sans les liens)
    emails: list = field(default_factory=list)      # {email, source, confiance, notes}
    page_contact: str = ""
    requetes: int = 0

    def faits(self) -> dict:
        """Résumé objectif du site, donné tel quel à l'IA."""
        if not self.site:
            return {"site": None, "remarque": "aucun site web trouvé dans la source"}
        if not self.accessible:
            return {"site": {"url": self.site, "accessible": False, "raison": self.erreur}}
        acc = self.pages[0]
        annee = max((p["annee_copyright"] for p in self.pages if p.get("annee_copyright")), default=None)
        par_type = {p["type"]: p for p in self.pages}
        textes = {"accueil": acc.get("texte", "")[:1800]}
        for t in ("a_propos", "services"):
            if t in par_type:
                textes[t] = par_type[t].get("texte", "")[:1200]
        return {"site": {
            "url": acc.get("url_finale") or acc["url"],
            "accessible": True,
            "https": acc["https"],
            "balise_viewport_mobile": acc["viewport"],
            "generateur_declare": acc["generateur"] or None,
            "annee_copyright_la_plus_recente": annee,
            "annee_actuelle": datetime.now().year,
            "titre": acc["titre"],
            "meta_description": acc["description"] or None,
            "formulaire_de_contact": any(p.get("formulaire") for p in self.pages),
            "telephone_cliquable": any(p.get("tel_cliquable") for p in self.pages),
            "reseaux_sociaux": sorted({r for p in self.pages for r in p.get("reseaux", [])}),
            "nombre_de_mots_accueil": acc["nb_mots"],
            "pages_visitees": [f"{p['type']} : {p.get('url_finale') or p['url']}" for p in self.pages],
            "page_mentions_legales_trouvee": "mentions" in par_type,
            "extraits_texte": textes,
        }}


def collecter(nav, site: str, verifier_mx=dns.domaine_recoit_mail, maxi: int = 6) -> Collecte:
    site = normaliser_url(site)
    col = Collecte(site=site)
    if not site:
        return col
    avant = nav.requetes
    try:
        statut, acc = nav.page(site, analyser_page)
        if statut >= 400 or not acc.get("url"):
            raise PageRefusee(f"le site répond {statut}")
    except PageRefusee as e:
        col.erreur = str(e)
        col.requetes = nav.requetes - avant
        return col
    col.accessible = True
    acc["type"] = "accueil"
    col.pages.append(acc)
    for type_, url in pages_a_visiter(acc, maxi):
        try:
            statut, p = nav.page(url, analyser_page)
        except PageRefusee:
            continue
        if statut < 400 and p.get("url"):
            p["type"] = type_
            col.pages.append(p)
            if type_ == "contact":
                col.page_contact = p.get("url_finale") or url
    site_dom = domaine(acc.get("url_finale") or site)
    meilleurs: dict = {}
    for p in col.pages:
        for e in p.get("emails", []):
            score, notes = evaluer_email(e["email"], site_dom, e["via"], p["type"], verifier_mx)
            if score <= 0:
                continue
            actuel = meilleurs.get(e["email"])
            if not actuel or score > actuel["confiance"]:
                meilleurs[e["email"]] = {"email": e["email"], "source": p.get("url_finale") or p["url"],
                                         "confiance": score, "notes": "; ".join(notes)}
    col.emails = sorted(meilleurs.values(), key=lambda x: -x["confiance"])
    for p in col.pages:
        p.pop("liens_internes", None)
    col.requetes = nav.requetes - avant
    return col


def collecter_plusieurs(nav, sites: list, verifier_mx=dns.domaine_recoit_mail, maxi: int = 6, fils: int = 4) -> list:
    """Plusieurs sites en parallèle (chaque site reste limité à 1 requête/s par le navigateur)."""
    with ThreadPoolExecutor(max_workers=max(1, fils)) as ex:
        return list(ex.map(lambda s: collecter(nav, s, verifier_mx, maxi), sites))
