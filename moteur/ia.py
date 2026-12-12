"""Analyse IA d'une entreprise + rédaction de ses deux emails, en UN SEUL appel.

- L'IA ne reçoit que des faits relevés (fiche + collecte du site) : chaque observation qu'elle
  fait doit citer sa « preuve », copiée des faits. Une preuve introuvable = avertissement.
- Résultat mis en cache (empreinte des faits + offre + version du prompt + modèle) :
  la même entreprise n'est jamais analysée (ni payée) deux fois.
- Fournisseurs interchangeables : anthropic (SDK officiel), ollama (local, gratuit), factice (tests).
- Tout email généré passe par `controler()` ; le moindre doute => validation humaine obligatoire.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from datetime import datetime

from .outils import iso, maintenant, sans_accents

VERSION_PROMPT = "2026-12-11.1"
ANGLES = ("creation_site", "refonte", "responsive", "clarte_offre", "autre_opportunite")
LIBELLES_ANGLE = {
    "creation_site": "Création de site", "refonte": "Refonte", "responsive": "Adaptation mobile",
    "clarte_offre": "Présentation des prestations", "autre_opportunite": "Autre opportunité",
}
# $ par million de jetons (entrée, sortie) — tarifs publics Anthropic au 03/11/2026
PRIX = {
    "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0),
    "claude-haiku-4-5": (1.0, 5.0), "claude-sonnet-5": (2.0, 10.0),
}
# Modèles où le repli serveur en cas de refus est disponible
AVEC_REPLI = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2"}
JETONS_ESTIMES = (2600, 900)        # ordre de grandeur d'un appel (entrée, sortie), pour les estimations

INTERDITS = [
    "je me permets", "suite à notre échange", "suite à notre conversation", "comme convenu", "comme promis",
    "notre partenariat", "cher client", "chère cliente", "j'ai été impressionné", "j'ai été impressionnée",
    "magnifique site", "superbe site", "votre site est magnifique", "félicitations pour", "bravo pour",
    "j'ai testé", "j'ai audité", "audit complet", "votre référencement", "premier sur google", "première page de google",
    "résultats garantis", "succès garanti", "offre limitée", "dernière chance", "urgent", "n'hésitez pas à me contacter",
    "je reviens vers vous suite",
]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["activite", "prestations", "positionnement", "presence_en_ligne", "qualite_site",
                 "observations", "angle", "email1", "email2", "a_verifier"],
    "properties": {
        "activite": {"type": "string"},
        "prestations": {"type": "array", "items": {"type": "string"}},
        "positionnement": {"type": "string"},
        "presence_en_ligne": {"type": "string"},
        "qualite_site": {"type": "string"},
        "observations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["fait", "preuve"],
            "properties": {"fait": {"type": "string"}, "preuve": {"type": "string"}}}},
        "angle": {"type": "object", "additionalProperties": False, "required": ["type", "resume", "justification"],
                  "properties": {"type": {"type": "string", "enum": list(ANGLES)},
                                 "resume": {"type": "string"}, "justification": {"type": "string"}}},
        "email1": {"type": "object", "additionalProperties": False, "required": ["objet", "corps"],
                   "properties": {"objet": {"type": "string"}, "corps": {"type": "string"}}},
        "email2": {"type": "object", "additionalProperties": False, "required": ["objet", "corps"],
                   "properties": {"objet": {"type": "string"}, "corps": {"type": "string"}}},
        "a_verifier": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEME = """Tu prépares des emails de prospection B2B en français, pour une petite entreprise qui contacte des professionnels.
On te donne : l'offre de l'expéditeur, la fiche publique d'une entreprise et des FAITS relevés automatiquement sur son site.

Règles absolues :
1. Tu n'utilises QUE les faits fournis. Tu n'inventes aucun défaut, aucune qualité, aucun chiffre, aucun client, aucun avis.
2. Chaque observation cite dans « preuve » un extrait copié tel quel des faits (une valeur ou un court passage de texte).
3. Tu ne prétends jamais avoir fait ce qui n'a pas été fait : pas de test de vitesse, pas d'audit, pas d'analyse de référencement,
   pas de visite « sur mobile ». Seule la présence ou l'absence d'éléments dans le code de la page a été relevée.
   Exemple correct : « votre page d'accueil ne déclare pas d'affichage adapté aux mobiles ». Incorrect : « votre site est illisible sur téléphone ».
4. Aucune relation existante sous-entendue : c'est un premier contact.
5. Pas de compliment artificiel, pas de flatterie, pas d'urgence, pas de promesse de résultat.

Choix de l'angle (le plus pertinent selon les faits) :
- creation_site : aucun site trouvé ou site inaccessible ;
- refonte : signes objectifs d'ancienneté (année de copyright ancienne, pas de https, pas de balise viewport) ;
- responsive : balise viewport absente ;
- clarte_offre : site en ligne mais peu de texte, prestations difficiles à identifier, pas de formulaire ni de téléphone cliquable ;
- autre_opportunite : le site semble correct ; propose un autre bénéfice concret de l'offre, sans critiquer le site.
Si l'offre de l'expéditeur n'a rien à voir avec les sites web, l'angle sert seulement à personnaliser l'accroche :
relie toujours l'observation à un bénéfice concret de l'offre réelle.

Email 1 :
- 70 à 130 mots, vouvoiement, ton simple et naturel, phrases courtes ;
- ne commence PAS par une formule de salutation et ne signe pas (elles sont ajoutées automatiquement) ;
- cite le nom de l'entreprise et UN élément réellement observé ;
- présente l'offre en une ou deux phrases et propose un contact simple (une réponse à l'email suffit) ;
- place la ligne {{lien_landing}} seule dans son propre paragraphe (elle devient un bouton) ;
- objet : moins de 60 caractères, sobre, sans majuscules abusives, sans « Re : » ;
- varie la structure : ne commence pas comme les débuts récents listés.

Email 2 (relance, envoyée quelques jours plus tard sans réponse) :
- 40 à 80 mots, n'ouvre pas par une salutation, ne signe pas ;
- n'est pas une copie de l'email 1 : apporte un autre bénéfice ou une question simple ;
- indique que c'est le dernier message, avec une sortie facile.

« a_verifier » : liste ce qu'un humain devrait vérifier avant l'envoi (doute sur un fait, adresse nominative…), ou laisse vide.
Réponds uniquement avec l'objet JSON demandé."""


class IAErreur(Exception):
    pass


# ------------------------------------------------------------------ outils
def _norm(t: str) -> str:
    t = sans_accents(str(t)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def _aplatir(obj) -> str:
    if isinstance(obj, dict):
        return " ".join(f"{k} {_aplatir(v)}" for k, v in obj.items())
    if isinstance(obj, list):
        return " ".join(_aplatir(v) for v in obj)
    if obj is None:
        return "null"
    if isinstance(obj, bool):
        return "true" if obj else "false"
    return str(obj)


def mots(t: str) -> int:
    return len([m for m in re.split(r"\s+", re.sub(r"\{\{[^}]*\}\}", "", t or "")) if m])


def debut(t: str, n: int = 4) -> str:
    return " ".join(_norm(t).split()[:n])


def empreinte(faits: dict, offre: str, fournisseur: str, modele: str) -> str:
    brut = json.dumps({"f": faits, "o": offre.strip(), "v": VERSION_PROMPT, "p": fournisseur, "m": modele},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(brut.encode()).hexdigest()


def cout(modele: str, entree: int, sortie: int) -> float:
    pe, ps = PRIX.get(modele, (0.0, 0.0))
    return round(entree * pe / 1e6 + sortie * ps / 1e6, 6)


def estimer(modele: str, n: int) -> float:
    return round(n * cout(modele, *JETONS_ESTIMES), 4)


def contenu_utilisateur(offre: str, fiche: dict, faits: dict, debuts_recents: list) -> str:
    return (
        f"<offre>\n{offre.strip()}\n</offre>\n\n"
        f"<fiche>\n{json.dumps(fiche, ensure_ascii=False, indent=1)}\n</fiche>\n\n"
        f"<faits>\n{json.dumps(faits, ensure_ascii=False, indent=1)}\n</faits>\n\n"
        f"<debuts_recents>\n" + "\n".join(f"- {d}" for d in debuts_recents[:15]) + "\n</debuts_recents>"
    )


# -------------------------------------------------------------- fournisseurs
class FournisseurAnthropic:
    nom = "anthropic"

    def __init__(self, cfg):
        self.modele = cfg.ia_modele
        try:
            import anthropic   # noqa: F401
        except ImportError:
            raise IAErreur("Le SDK Anthropic n'est pas installé : python3 -m pip install --user anthropic") from None
        import anthropic
        self._sdk = anthropic
        kwargs = {"api_key": cfg.anthropic_api_key} if cfg.anthropic_api_key else {}
        self.client = anthropic.Anthropic(max_retries=3, timeout=120, **kwargs)

    def appeler(self, contenu: str) -> tuple:
        sdk = self._sdk
        params = dict(
            model=self.modele, max_tokens=6000, system=SYSTEME,
            messages=[{"role": "user", "content": contenu}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        try:
            if self.modele in AVEC_REPLI:
                rep = self.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
            else:
                rep = self.client.messages.create(**params)
        except sdk.AuthenticationError:
            raise IAErreur("Clé Anthropic refusée : vérifiez ANTHROPIC_API_KEY (ou lancez « ant auth login »).") from None
        except sdk.RateLimitError:
            raise IAErreur("Limite de débit Anthropic atteinte malgré les nouvelles tentatives : réessayez plus tard.") from None
        except sdk.BadRequestError as e:
            raise IAErreur(f"Requête refusée par Anthropic : {e.message}") from None
        except sdk.APIStatusError as e:
            raise IAErreur(f"Erreur Anthropic {e.status_code} : {e.message}") from None
        except sdk.APIConnectionError:
            raise IAErreur("Anthropic injoignable (connexion réseau).") from None
        if rep.stop_reason == "refusal":
            raise IAErreur("Le modèle a refusé de traiter cette entreprise.")
        if rep.stop_reason == "max_tokens":
            raise IAErreur("Réponse de l'IA tronquée (max_tokens).")
        texte = next((b.text for b in rep.content if b.type == "text"), "")
        try:
            data = json.loads(texte)
        except json.JSONDecodeError:
            raise IAErreur("Réponse de l'IA illisible (JSON invalide).") from None
        u = rep.usage
        return data, u.input_tokens, u.output_tokens


class FournisseurOllama:
    """Modèle local via Ollama (gratuit) : IA_FOURNISSEUR=ollama, IA_MODELE=qwen2.5:7b par exemple."""
    nom = "ollama"

    def __init__(self, cfg):
        self.modele = cfg.ia_modele
        self.url = cfg.ollama_url.rstrip("/") + "/api/chat"

    def appeler(self, contenu: str) -> tuple:
        corps = json.dumps({"model": self.modele, "stream": False, "format": SCHEMA, "options": {"temperature": 0.4},
                            "messages": [{"role": "system", "content": SYSTEME}, {"role": "user", "content": contenu}]}).encode()
        req = urllib.request.Request(self.url, data=corps, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                rep = json.loads(r.read().decode())
        except Exception as e:      # noqa: BLE001
            raise IAErreur(f"Ollama injoignable sur {self.url} ({e}).") from None
        try:
            data = json.loads(rep["message"]["content"])
        except (KeyError, json.JSONDecodeError):
            raise IAErreur("Réponse d'Ollama illisible.") from None
        return data, rep.get("prompt_eval_count", 0), rep.get("eval_count", 0)


class FournisseurFactice:
    """Sans IA : texte construit à partir des faits. Sert aux tests et au mode --dry-run (aucun coût)."""
    nom = "factice"

    def __init__(self, cfg=None):
        self.modele = "factice"
        self.appels = 0

    def appeler(self, contenu: str) -> tuple:
        self.appels += 1
        fiche = json.loads(re.search(r"<fiche>\n(.*?)\n</fiche>", contenu, re.S).group(1))
        faits = json.loads(re.search(r"<faits>\n(.*?)\n</faits>", contenu, re.S).group(1))
        nom = fiche.get("nom", "votre entreprise")
        site = faits.get("site")
        if not site or not site.get("accessible"):
            angle, fait, preuve = "creation_site", "Aucun site web trouvé", "aucun site web trouvé dans la source"
            if site:
                fait, preuve = "Site inaccessible", str(site.get("raison", "false"))
        elif not site.get("balise_viewport_mobile"):
            angle, fait, preuve = "responsive", "Pas de balise viewport", "balise_viewport_mobile false"
        else:
            angle, fait, preuve = "autre_opportunite", f"Titre du site : {site.get('titre')}", str(site.get("titre") or "true")
        corps1 = (f"En cherchant des professionnels comme {nom}, j'ai relevé un point précis : {fait.lower()}.\n\n"
                  "Nous aidons les artisans à gagner des clients avec un outil simple, sans engagement, "
                  "pensé pour les petites entreprises de la région. L'idée est de vous faire gagner du temps "
                  "sur la recherche de nouveaux chantiers et de vous présenter au bon moment.\n\n"
                  "{{lien_landing}}\n\n"
                  "Si cela vous parle, une simple réponse à cet email suffit : je vous explique en cinq minutes.")
        corps2 = ("Un dernier mot sur mon message de la semaine dernière : l'essai est gratuit et ne demande "
                  "aucune installation. Si le sujet ne vous concerne pas, dites-le moi simplement et je ne vous "
                  "écrirai plus. Bonne fin de semaine à vous et à votre équipe.")
        data = {
            "activite": fiche.get("metier", ""), "prestations": [], "positionnement": "non déterminé (mode sans IA)",
            "presence_en_ligne": "site trouvé" if site else "aucun site trouvé", "qualite_site": fait,
            "observations": [{"fait": fait, "preuve": preuve}],
            "angle": {"type": angle, "resume": LIBELLES_ANGLE[angle], "justification": fait},
            "email1": {"objet": f"Une idée pour {nom}"[:60], "corps": corps1},
            "email2": {"objet": f"{nom} : dernier message", "corps": corps2},
            "a_verifier": ["texte généré sans IA (mode test)"],
        }
        return data, 0, 0


def creer_fournisseur(cfg, nom: str | None = None):
    nom = (nom or cfg.ia_fournisseur or "anthropic").lower()
    if nom == "anthropic":
        return FournisseurAnthropic(cfg)
    if nom == "ollama":
        return FournisseurOllama(cfg)
    if nom == "factice":
        return FournisseurFactice(cfg)
    raise IAErreur(f"Fournisseur IA inconnu : {nom} (anthropic, ollama ou factice).")


# --------------------------------------------------------------- contrôles
def controler(data: dict, faits: dict, fiche: dict, debuts_recents: list) -> tuple:
    """Vérifie et nettoie la réponse de l'IA. Renvoie (data corrigée, avertissements)."""
    av = []
    reference = _norm(_aplatir(faits) + " " + _aplatir(fiche))
    for o in data.get("observations", []):
        p = _norm(o.get("preuve", ""))
        if not p or p not in reference:
            av.append(f"Preuve introuvable dans les faits relevés : « {o.get('preuve', '')[:80]} » ({o.get('fait', '')[:80]})")
    if not data.get("observations"):
        av.append("Aucune observation justifiée.")

    site = faits.get("site")
    angle = (data.get("angle") or {}).get("type")
    if angle == "creation_site" and site and site.get("accessible"):
        av.append("Angle « création de site » alors qu'un site accessible a été trouvé.")
    if angle == "responsive" and (not site or not site.get("accessible") or site.get("balise_viewport_mobile")):
        av.append("Angle « mobile » non justifié par les faits (balise viewport présente ou site absent).")
    if angle == "refonte":
        an = (site or {}).get("annee_copyright_la_plus_recente")
        signes = site and site.get("accessible") and (
            (an and an <= datetime.now().year - 4) or site.get("https") is False or site.get("balise_viewport_mobile") is False)
        if not signes:
            av.append("Angle « refonte » sans signe objectif d'ancienneté dans les faits.")

    nom = fiche.get("nom", "")
    for cle, mini, maxi in (("email1", 50, 170), ("email2", 25, 110)):
        e = data.get(cle) or {}
        objet = " ".join((e.get("objet") or "").split())
        corps = (e.get("corps") or "").replace("\r\n", "\n").strip()
        corps = re.sub(r"\{\{\s*(?!lien_landing\b)[^}]*\}\}", "", corps)      # seule variable permise
        corps = re.sub(r"^(bonjour|madame|monsieur)[^\n]*\n+", "", corps, flags=re.I).strip()
        corps = re.sub(r"\n+(cordialement|bien cordialement|bonne journée|à bientôt)[^\n]*$", "", corps, flags=re.I).strip()
        if not objet or not corps:
            av.append(f"{cle} : objet ou texte vide.")
        n = mots(corps)
        if n < mini or n > maxi:
            av.append(f"{cle} : {n} mots (attendu {mini}–{maxi}).")
        if re.match(r"^(re|tr|fwd?)\s*:", objet, re.I):
            av.append(f"{cle} : l'objet laisse croire à un échange existant (« Re : »).")
        if len(objet) > 70:
            av.append(f"{cle} : objet trop long ({len(objet)} caractères).")
        bas = (objet + " " + corps).lower()
        for x in INTERDITS:
            if x in bas:
                av.append(f"{cle} : expression à éviter « {x} ».")
        e["objet"], e["corps"] = objet, corps
        data[cle] = e

    c1 = data["email1"]["corps"]
    if "{{lien_landing}}" not in c1:
        paras = [p for p in c1.split("\n\n") if p.strip()]
        paras.insert(max(1, len(paras) - 1), "{{lien_landing}}")
        data["email1"]["corps"] = "\n\n".join(paras)
    if nom and not _contient_nom(c1, nom):
        av.append("Email 1 : le nom de l'entreprise n'apparaît pas.")
    if debut(c1) and debut(c1) in [debut(d) for d in debuts_recents]:
        av.append("Email 1 : commence comme un email récent (à varier).")
    m1, m2 = set(_norm(c1).split()), set(_norm(data["email2"]["corps"]).split())
    if m1 and m2 and len(m1 & m2) / len(m1 | m2) > 0.5:
        av.append("La relance ressemble trop au premier email.")
    for x in data.get("a_verifier") or []:
        if x.strip():
            av.append("À vérifier : " + x.strip())
    return data, av


def _contient_nom(texte: str, nom: str) -> bool:
    t = _norm(texte)
    n = _norm(nom)
    if n and n in t:
        return True
    significatifs = [m for m in n.split() if len(m) >= 4 and m not in ("sarl", "earl", "eurl", "entreprise", "societe", "ets")]
    return bool(significatifs) and any(m in t.split() for m in significatifs)


# ---------------------------------------------------------- point d'entrée
def analyser(base, fournisseur, offre: str, fiche: dict, faits: dict, debuts_recents: list, prospect_id=None, forcer=False) -> dict:
    """Analyse + rédaction (avec cache). Renvoie {cle, donnees, avertissements, cout_usd, depuis_cache}."""
    cle = empreinte({"fiche": fiche, "faits": faits}, offre, fournisseur.nom, fournisseur.modele)
    en_cache = base.q1("SELECT * FROM analyses WHERE cle = ?", (cle,)) if base and not forcer else None
    if en_cache:
        data = json.loads(en_cache["donnees"])
        depuis_cache, cout_usd = True, 0.0
    else:
        data, je, js = fournisseur.appeler(contenu_utilisateur(offre, fiche, faits, debuts_recents))
        depuis_cache, cout_usd = False, cout(fournisseur.modele, je, js)
        if base:
            base.ex("INSERT OR REPLACE INTO analyses (cle, prospect_id, fournisseur, modele, donnees, jetons_entree, jetons_sortie, cout_usd, cree_le) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cle, prospect_id, fournisseur.nom, fournisseur.modele, json.dumps(data, ensure_ascii=False), je, js, cout_usd, iso(maintenant())))
    data, av = controler(data, faits, fiche, debuts_recents)
    return {"cle": cle, "donnees": data, "avertissements": av, "cout_usd": cout_usd, "depuis_cache": depuis_cache}
