"""Recherche d'entreprises dans des sources publiques.

- Zone : geo.api.gouv.fr (API publique de l'État, gratuite) convertit ville, code postal,
  département ou région en codes INSEE.
- OpenStreetMap via l'API Overpass (gratuit, licence ODbL : citer « © OpenStreetMap »).
  Les métiers sont traduits en étiquettes OSM (craft=plumber…).
- Apify « Google Maps » (optionnel, payant, APIFY_TOKEN) : même acteur que l'outil « prospecteur ».
  Plafond de dépense par recherche (APIFY_BUDGET_USD).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from .outils import sans_accents

GEO = "https://geo.api.gouv.fr"
OVERPASS = "https://overpass-api.de/api/interpreter"
APIFY_ACTEUR = "compass~crawler-google-places"
APIFY_PRIX_LIEU = 0.004          # $ par lieu (tarif constaté sur le compte prospecteur)

# Métier (sans accents, minuscules) -> étiquettes OpenStreetMap
METIERS_OSM = {
    "plombier": [("craft", "plumber")],
    "chauffagiste": [("craft", "hvac"), ("craft", "heating_engineer")],
    "electricien": [("craft", "electrician")],
    "menuisier": [("craft", "carpenter"), ("craft", "joiner"), ("shop", "doors"), ("shop", "windows")],
    "charpentier": [("craft", "carpenter")],
    "macon": [("craft", "builder"), ("craft", "stonemason")],
    "couvreur": [("craft", "roofer")],
    "peintre": [("craft", "painter")],
    "plaquiste": [("craft", "plasterer"), ("craft", "drywall")],
    "carreleur": [("craft", "tiler")],
    "serrurier": [("craft", "locksmith"), ("shop", "locksmith")],
    "paysagiste": [("craft", "gardener"), ("craft", "landscaper")],
    "vitrier": [("craft", "glaziery")],
    "architecte": [("office", "architect")],
    "terrassier": [("craft", "builder")],
    "cuisiniste": [("shop", "kitchen")],
    "pisciniste": [("shop", "swimming_pool"), ("craft", "swimming_pool_builder")],
    "negoce materiaux": [("shop", "trade"), ("shop", "building_materials")],
    "fenetres": [("shop", "windows"), ("craft", "window_construction")],
    "climatisation": [("craft", "hvac")],
    "isolation": [("craft", "insulation")],
    "coiffeur": [("shop", "hairdresser")],
    "estheticienne": [("shop", "beauty")],
    "boulanger": [("shop", "bakery")],
    "boucher": [("shop", "butcher")],
    "fleuriste": [("shop", "florist")],
    "opticien": [("shop", "optician")],
    "garagiste": [("shop", "car_repair")],
    "restaurant": [("amenity", "restaurant")],
    "agence immobiliere": [("office", "estate_agent")],
    "comptable": [("office", "accountant")],
    "avocat": [("office", "lawyer")],
    "photographe": [("craft", "photographer"), ("shop", "photo")],
    "fromager": [("shop", "cheese")],
    "caviste": [("shop", "wine")],
}


def cle_metier(m: str) -> str:
    m = sans_accents(m or "").lower().strip()
    m = re.sub(r"[^a-z ]+", " ", m)
    m = " ".join(m.split())
    if m.endswith("s") and m[:-1] in METIERS_OSM:
        m = m[:-1]
    return m


def metiers_connus() -> list:
    return sorted(METIERS_OSM)


@dataclass
class Zone:
    libelle: str
    type: str                                        # commune, departement, region
    codes_insee: list = field(default_factory=list)  # code(s) pour les zones OSM
    code_departement: str = ""


@dataclass
class Candidat:
    cle: str                     # identifiant stable (osm:node/123, place:ChIJ…)
    nom: str
    metier: str
    ville: str = ""
    adresse: str = ""
    code_postal: str = ""
    site: str = ""
    telephone: str = ""
    email: str = ""              # email PUBLIÉ par la source (ex. étiquette OSM), jamais deviné
    description: str = ""
    categorie: str = ""
    note: float | None = None
    nb_avis: int | None = None
    source: str = ""
    ferme: bool = False


# ------------------------------------------------------------------ zone
def resoudre_zone(nav, texte: str) -> Zone:
    t = (texte or "").strip()
    if not t:
        raise ValueError("Indiquez une zone (ville, code postal, département ou région).")
    bas = sans_accents(t).lower()
    champs = "fields=nom,code,codesPostaux,codeDepartement,population"

    if re.fullmatch(r"\d{5}", t):           # code postal : toutes les communes qui l'utilisent
        communes = nav.json(f"{GEO}/communes?codePostal={t}&{champs}")
        if not communes:
            raise ValueError(f"Code postal {t} inconnu.")
        return Zone(f"{t} ({', '.join(c['nom'] for c in communes)})", "commune", [c["code"] for c in communes],
                    communes[0].get("codeDepartement", ""))
    if re.fullmatch(r"(\d{2,3}|2a|2b)", bas):
        d = nav.json(f"{GEO}/departements/{bas.upper()}")
        return Zone(f"{d['nom']} ({d['code']})", "departement", [d["code"]], d["code"])

    m = re.match(r"^(departement|dept|region)\s+(de |du |des |d')?(.+)$", bas)
    if m:
        genre, nom = m.group(1), m.group(3)
        if genre == "region":
            return _region(nav, nom, t)
        return _departement(nav, nom, t)

    communes = nav.json(f"{GEO}/communes?nom={quote(t)}&{champs}&boost=population&limit=5")
    exactes = [c for c in communes if sans_accents(c["nom"]).lower() == bas]
    if exactes:
        c = max(exactes, key=lambda x: x.get("population") or 0)
        return Zone(f"{c['nom']} ({c.get('codeDepartement', '')})", "commune", [c["code"]], c.get("codeDepartement", ""))
    try:
        return _departement(nav, bas, t)
    except ValueError:
        pass
    try:
        return _region(nav, bas, t)
    except ValueError:
        pass
    if communes:
        c = communes[0]
        return Zone(f"{c['nom']} ({c.get('codeDepartement', '')})", "commune", [c["code"]], c.get("codeDepartement", ""))
    raise ValueError(f"Zone « {t} » introuvable.")


def _departement(nav, nom, brut) -> Zone:
    res = nav.json(f"{GEO}/departements?nom={quote(nom)}")
    res = [d for d in res if sans_accents(d["nom"]).lower() == sans_accents(nom).lower()] or res[:1]
    if not res:
        raise ValueError(f"Département « {brut} » introuvable.")
    d = res[0]
    return Zone(f"{d['nom']} ({d['code']})", "departement", [d["code"]], d["code"])


def _region(nav, nom, brut) -> Zone:
    res = nav.json(f"{GEO}/regions?nom={quote(nom)}")
    res = [r for r in res if sans_accents(r["nom"]).lower() == sans_accents(nom).lower()] or res[:1]
    if not res:
        raise ValueError(f"Région « {brut} » introuvable.")
    r = res[0]
    return Zone(r["nom"], "region", [r["code"]])


# --------------------------------------------------------- OpenStreetMap
class SourceOSM:
    nom = "OpenStreetMap"
    cout_par_resultat = 0.0

    def __init__(self, nav, url: str = OVERPASS):
        self.nav = nav
        self.url = url

    def requete(self, metier: str, zone: Zone, limite: int) -> str:
        etiquettes = METIERS_OSM.get(cle_metier(metier))
        if not etiquettes:
            raise ValueError(f"Métier « {metier} » non reconnu pour OpenStreetMap. Métiers disponibles : "
                             + ", ".join(metiers_connus()) + ". (Ou utilisez la source Apify.)")
        niveau = {"commune": "8", "departement": "6", "region": "4"}[zone.type]
        zones = "".join(f'area["ref:INSEE"="{c}"]["boundary"="administrative"]["admin_level"="{niveau}"];' for c in zone.codes_insee)
        filtres = "".join(f'nwr["{k}"="{v}"]["name"](area.z);' for k, v in etiquettes)
        return f"[out:json][timeout:90];({zones})->.z;({filtres});out center tags {int(limite)};"

    def rechercher(self, metier: str, zone: Zone, limite: int) -> list:
        data = self.nav.json(self.url, urlencode({"data": self.requete(metier, zone, limite)}).encode(),
                             {"Content-Type": "application/x-www-form-urlencoded"}, delai=120)
        out = []
        for el in data.get("elements", []):
            t = el.get("tags", {})
            if t.get("disused") or t.get("abandoned") or "disused:shop" in t or "was:craft" in t:
                continue
            nom = t.get("name", "").strip()
            if not nom:
                continue
            adresse = " ".join(x for x in (t.get("addr:housenumber", ""), t.get("addr:street", "")) if x).strip()
            out.append(Candidat(
                cle=f"osm:{el['type']}/{el['id']}",
                nom=nom,
                metier=metier,
                ville=t.get("addr:city", "") or (zone.libelle.split(" (")[0] if zone.type == "commune" and len(zone.codes_insee) == 1 else ""),
                adresse=adresse,
                code_postal=t.get("addr:postcode", ""),
                site=t.get("website") or t.get("contact:website") or t.get("url") or "",
                telephone=t.get("phone") or t.get("contact:phone") or t.get("contact:mobile") or "",
                email=t.get("email") or t.get("contact:email") or "",
                description=t.get("description", ""),
                categorie=next((f"{k}={t[k]}" for k in ("craft", "shop", "office", "amenity") if k in t), ""),
                source="OpenStreetMap (© contributeurs OSM, ODbL)",
            ))
        return out


# ----------------------------------------------------------------- Apify
class SourceApify:
    nom = "Google Maps (Apify)"
    cout_par_resultat = APIFY_PRIX_LIEU

    def __init__(self, nav, token: str, budget_usd: float):
        if not token:
            raise ValueError("APIFY_TOKEN manquant dans emailing/.env (source Apify).")
        self.nav = nav
        self.token = token
        self.budget = budget_usd

    def rechercher(self, metier: str, zone: Zone, limite: int) -> list:
        max_lieux = int(min(limite, self.budget / APIFY_PRIX_LIEU))
        if max_lieux <= 0:
            raise ValueError("Budget Apify insuffisant (APIFY_BUDGET_USD).")
        entree = {
            "searchStringsArray": [metier], "locationQuery": f"{zone.libelle.split(' (')[0]}, France",
            "language": "fr", "maxCrawledPlacesPerSearch": max_lieux, "website": "allPlaces",
            # options payantes désactivées (comme dans prospecteur)
            "skipClosedPlaces": False, "scrapePlaceDetailPage": False, "scrapeContacts": False,
            "maximumLeadsEnrichmentRecords": 0, "maxReviews": 0, "maxImages": 0, "maxQuestions": 0,
            "scrapeReviewsPersonalData": False, "includeWebResults": False, "scrapeDirectories": False,
        }
        url = f"https://api.apify.com/v2/acts/{APIFY_ACTEUR}/run-sync-get-dataset-items?timeout=280"
        items = self.nav.json(url, json.dumps(entree).encode(),
                              {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"}, delai=300)
        out = []
        for it in items or []:
            if not it.get("title"):
                continue
            out.append(Candidat(
                cle=f"place:{it.get('placeId')}" if it.get("placeId") else f"nom:{it['title']}|{it.get('city', '')}",
                nom=it["title"], metier=metier, ville=it.get("city") or "", adresse=it.get("street") or it.get("address") or "",
                code_postal=it.get("postalCode") or "", site=it.get("website") or "", telephone=it.get("phone") or "",
                categorie=it.get("categoryName") or "", note=it.get("totalScore"), nb_avis=it.get("reviewsCount"),
                ferme=bool(it.get("permanentlyClosed") or it.get("temporarilyClosed")),
                source="Google Maps (via Apify)",
            ))
        return out


class SourceListe:
    """Source figée (tests et démonstrations)."""
    nom = "Liste"
    cout_par_resultat = 0.0

    def __init__(self, candidats: list):
        self.candidats = candidats

    def rechercher(self, metier, zone, limite):
        return [c for c in self.candidats if cle_metier(c.metier) == cle_metier(metier)][:limite]


def creer_source(nom: str, nav, cfg):
    nom = (nom or cfg.recherche_source or "osm").lower()
    if nom == "osm":
        return SourceOSM(nav)
    if nom == "apify":
        return SourceApify(nav, cfg.apify_token, cfg.apify_budget_usd)
    raise ValueError(f"Source inconnue : {nom} (osm ou apify).")
