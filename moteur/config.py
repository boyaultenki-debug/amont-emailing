"""Configuration : lue depuis emailing/.env puis les variables d'environnement.

Aucun identifiant n'est écrit dans le code. Voir .env.example et README.md.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, fields
from pathlib import Path
from zoneinfo import ZoneInfo

RACINE = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    # --- SMTP (service d'envoi du domaine secondaire) ---
    smtp_hote: str = ""
    smtp_port: int = 587
    smtp_securite: str = "starttls"          # starttls | ssl | aucune (aucune : uniquement en local, pour les tests)
    smtp_utilisateur: str = ""
    smtp_mot_de_passe: str = ""
    adresse_retour: str = ""                 # MAIL FROM (rebonds). Par défaut : l'expéditeur

    # --- Expéditeur ---
    expediteur_email: str = ""
    expediteur_nom: str = ""
    repondre_a: str = ""
    domaine_principal: str = ""              # domaine du site principal, qui ne doit PAS servir à prospecter
    dkim_selecteur: str = ""                 # ex. « resend » chez Resend
    spf_domaine: str = ""                    # où chercher le SPF (Resend : send.<domaine>). Défaut : domaine d'envoi

    # --- Mentions obligatoires (identification de l'expéditeur) ---
    societe_raison_sociale: str = ""
    societe_siren: str = ""
    societe_adresse: str = ""
    societe_contact: str = ""                # email ou téléphone pour nous joindre
    lien_confidentialite: str = ""

    # --- Liens ---
    lien_landing: str = ""
    libelle_bouton: str = "Découvrir le service"
    url_desinscription: str = ""             # URL PUBLIQUE du serveur de désinscription (défaut : local, pour les essais)
    secret_desinscription: str = ""
    desinscription_mode: str = "local"       # local (page servie par l'application) | worker (page Cloudflare toujours en ligne)
    desinscription_jeton_synchro: str = ""   # mode worker : jeton de lecture de la liste (identique à JETON_SYNCHRO du Worker)

    # --- Mode test ---
    email_test: str = ""

    # --- Rythme et limites ---
    quota_jour: int = 50
    intervalle_min_s: int = 120
    intervalle_max_s: int = 240
    heure_debut: int = 9
    heure_fin: int = 18
    jours_ouvres: bool = True
    delai_entre_campagnes_jours: int = 90
    max_tentatives: int = 3

    # --- Coupe-circuit ---
    seuil_erreur_pourcent: float = 20.0
    seuil_invalides_pourcent: float = 10.0
    erreurs_consecutives_max: int = 3

    # --- Reprise ---
    auto_reprise: bool = False

    # --- Boîte de réception (réponses, STOP, rebonds) : optionnel ---
    imap_hote: str = ""
    imap_port: int = 993
    imap_utilisateur: str = ""
    imap_mot_de_passe: str = ""
    imap_dossier: str = "INBOX"

    # --- Prospection automatique ---
    # ce que vous proposez (l'IA relie ses observations à cette offre). Défaut : Alertes Chantiers, d'après le
    # script d'appel v2 (Notion « Suivi des appels – Test 7 jours »). À remplacer dans .env si l'offre change.
    offre_description: str = (
        "Alertes Chantiers : chaque semaine, par email, les nouveaux permis de construire accordés dans un rayon "
        "d'environ 30 km autour de l'entreprise (Isère uniquement pour l'instant), avec un courrier prêt à envoyer au "
        "propriétaire. Pour les négoces, cuisinistes, fabricants de fenêtres ou piscinistes : la liste des nouveaux "
        "chantiers autour de chaque agence, classés par type de travaux. Source : permis publiés par l'État (Sitadel), "
        "mis à jour une fois par mois avec environ un mois de décalage. Règles : ne jamais promettre une alerte "
        "quotidienne ni « plus fraîche » qu'un concurrent, ne jamais promettre l'alerte « chantier qui démarre », "
        "ne jamais dénigrer un concurrent (Filon) ; nos deux arguments : le rayon local et le courrier au propriétaire. "
        "Proposer d'envoyer un exemple réel d'alerte de leur secteur."
    )
    recherche_source: str = "osm"            # osm (OpenStreetMap, gratuit) | apify (Google Maps, payant)
    email_confiance_min: int = 60            # en dessous : adresse jugée non fiable, l'entreprise est passée
    collecte_delai_s: float = 1.0            # pause minimale entre deux requêtes vers un même site
    collecte_pages_max: int = 6              # pages visitées par site (accueil, contact, à propos, mentions légales…)
    collecte_cache_jours: int = 30
    user_agent_contact: str = ""             # optionnel : URL ou email d'info ajouté au User-Agent du robot
    apify_token: str = ""
    apify_budget_usd: float = 2.0            # plafond de dépense Apify par recherche

    # --- IA (analyse + rédaction : 1 appel par entreprise, mis en cache) ---
    ia_fournisseur: str = "anthropic"        # anthropic | ollama (local, gratuit) | factice (tests, sans IA)
    ia_modele: str = "claude-haiku-5-5"
    anthropic_api_key: str = ""              # facultatif si « ant auth login » a été fait
    ollama_url: str = "http://127.0.0.1:11434"
    ia_budget_usd: float = 1.0               # plafond de dépense IA par recherche
    auto_validation: bool = False            # True : les emails sans avertissement sont validés sans relecture

    # --- Application ---
    port_admin: int = 8765
    # Accès à l'interface depuis Internet (tunnel Cloudflare) : mot de passe obligatoire, 16 caractères minimum.
    # Vide = interface accessible uniquement depuis ce Mac (127.0.0.1).
    admin_mot_de_passe: str = ""
    # Noms d'hôte publics acceptés, séparés par des virgules ; « .trycloudflare.com » accepte tout sous-domaine.
    admin_hotes_publics: str = ".trycloudflare.com"
    port_desinscription: int = 8766
    hote_desinscription: str = "127.0.0.1"
    dossier_donnees: str = ""
    fuseau: str = "Europe/Paris"

    @property
    def domaine_envoi(self) -> str:
        return self.expediteur_email.rsplit("@", 1)[-1].lower() if "@" in self.expediteur_email else ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.fuseau)

    def publique(self) -> dict:
        """Valeurs affichables dans l'interface (jamais les secrets)."""
        secrets = {"smtp_mot_de_passe", "imap_mot_de_passe", "secret_desinscription", "anthropic_api_key", "apify_token", "desinscription_jeton_synchro", "admin_mot_de_passe"}
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            out[f.name] = ("••••••" if v else "") if f.name in secrets else v
        out["domaine_envoi"] = self.domaine_envoi
        return out


def lire_fichier_env(chemin: Path) -> dict:
    valeurs: dict = {}
    if not chemin.exists():
        return valeurs
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, val = ligne.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        else:
            val = re.sub(r"\s+#.*$", "", val)      # commentaire en fin de ligne : « CLE=valeur   # explication »
        valeurs[cle.strip()] = val
    return valeurs


def charger(env: dict | None = None, fichier: Path | None = None) -> Config:
    if env is None:
        valeurs = lire_fichier_env(fichier or RACINE / ".env")
        valeurs.update(os.environ)
    else:
        valeurs = dict(env)
    kwargs = {}
    for f in fields(Config):
        brut = valeurs.get(f.name.upper())
        if brut is None or str(brut).strip() == "":
            continue
        brut = str(brut).strip()
        defaut = f.default
        try:
            if isinstance(defaut, bool):
                kwargs[f.name] = brut.lower() in ("1", "true", "oui", "yes", "vrai")
            elif isinstance(defaut, int):
                kwargs[f.name] = int(brut)
            elif isinstance(defaut, float):
                kwargs[f.name] = float(brut.replace(",", "."))
            else:
                kwargs[f.name] = brut
        except ValueError:
            raise ValueError(f"Variable {f.name.upper()} : valeur invalide « {brut[:40]} »") from None
    cfg = Config(**kwargs)
    if not cfg.url_desinscription:
        cfg.url_desinscription = f"http://127.0.0.1:{cfg.port_desinscription}"
    if not cfg.dossier_donnees:
        cfg.dossier_donnees = str(RACINE / "donnees")
    return cfg
