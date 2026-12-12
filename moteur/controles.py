"""Vérifications de configuration avant tout envoi (test ou réel)."""
from __future__ import annotations

from urllib.parse import urlsplit

from . import dns, synchro
from .outils import email_valide, normaliser_email

LOCAUX = {"localhost", "127.0.0.1", "::1"}


def _c(nom, ok, detail="", bloquant=True):
    return {"nom": nom, "ok": bool(ok), "bloquant": bloquant, "detail": detail}


def verifier(cfg, mode: str = "reel", expediteur=None, tester_smtp: bool = True, verifier_dns: bool = True) -> list:
    reel = mode == "reel"
    out = []

    # --- SMTP ---
    manquants = [n for n, v in (("SMTP_HOTE", cfg.smtp_hote), ("SMTP_UTILISATEUR", cfg.smtp_utilisateur),
                                ("SMTP_MOT_DE_PASSE", cfg.smtp_mot_de_passe)) if not v]
    local = cfg.smtp_hote in LOCAUX
    if local:
        manquants = [m for m in manquants if m == "SMTP_HOTE"]
    out.append(_c("Paramètres SMTP", not manquants, "Manquant : " + ", ".join(manquants) if manquants else
                  f"{cfg.smtp_hote}:{cfg.smtp_port} ({cfg.smtp_securite})"))
    securite_ok = cfg.smtp_securite in ("starttls", "ssl") or (cfg.smtp_securite == "aucune" and local)
    out.append(_c("Connexion chiffrée", securite_ok,
                  "SMTP_SECURITE doit valoir starttls ou ssl" if not securite_ok else cfg.smtp_securite))

    # --- Expéditeur et domaine secondaire ---
    exp = normaliser_email(cfg.expediteur_email)
    out.append(_c("Adresse d'expédition", email_valide(exp) and bool(cfg.expediteur_nom),
                  exp or "EXPEDITEUR_EMAIL et EXPEDITEUR_NOM sont obligatoires"))
    if cfg.domaine_principal:
        separe = cfg.domaine_envoi != cfg.domaine_principal.lower()
        out.append(_c("Domaine secondaire dédié à la prospection", separe,
                      f"{cfg.domaine_envoi} (site principal : {cfg.domaine_principal})" if separe
                      else "Vous envoyez depuis le domaine principal : utilisez un domaine secondaire"))
    else:
        out.append(_c("Domaine secondaire dédié à la prospection", False,
                      "Renseignez DOMAINE_PRINCIPAL pour vérifier qu'il diffère du domaine d'envoi", bloquant=False))

    # --- Désinscription ---
    out.append(_c("Secret des liens de désinscription", len(cfg.secret_desinscription) >= 32,
                  "SECRET_DESINSCRIPTION : 32 caractères minimum (openssl rand -hex 32)"
                  if len(cfg.secret_desinscription) < 32 else "OK"))
    url = urlsplit(cfg.url_desinscription)
    public = url.scheme == "https" and url.hostname not in LOCAUX
    out.append(_c("Lien de désinscription accessible publiquement", public,
                  cfg.url_desinscription if public else
                  f"{cfg.url_desinscription} n'est pas joignable par les prospects (HTTPS public requis)",
                  bloquant=reel))
    if cfg.desinscription_mode == "worker":
        jeton_ok = len(cfg.desinscription_jeton_synchro) >= 32
        detail = "DESINSCRIPTION_JETON_SYNCHRO : 32 caractères minimum (le même que JETON_SYNCHRO du Worker)"
        ok = jeton_ok
        if jeton_ok and tester_smtp and public:
            try:
                r = synchro.recuperer(cfg)
                detail = f"liste récupérée ({len(r)} désinscrit(s))"
            except RuntimeError as e:
                ok, detail = False, str(e)
        elif jeton_ok:
            detail = "jeton présent (vérifié au lancement)"
        out.append(_c("Synchronisation des désinscriptions (page en ligne)", ok, detail, bloquant=reel))
    elif cfg.desinscription_mode != "local":
        out.append(_c("Mode de désinscription", False, "DESINSCRIPTION_MODE : local ou worker"))

    # --- Mode test ---
    if mode == "test":
        t = normaliser_email(cfg.email_test)
        out.append(_c("Adresse de test", email_valide(t), t or "EMAIL_TEST manquant"))

    if reel:
        # --- Mentions obligatoires ---
        manq = [n for n, v in (("SOCIETE_RAISON_SOCIALE", cfg.societe_raison_sociale),
                               ("SOCIETE_ADRESSE", cfg.societe_adresse), ("SOCIETE_CONTACT", cfg.societe_contact)) if not v]
        out.append(_c("Identification de l'expéditeur", not manq, "Manquant : " + ", ".join(manq) if manq else
                      cfg.societe_raison_sociale))
        out.append(_c("SIREN dans les mentions", bool(cfg.societe_siren), cfg.societe_siren or "SOCIETE_SIREN vide",
                      bloquant=False))
        landing = urlsplit(cfg.lien_landing)
        out.append(_c("Lien vers la landing page", landing.scheme == "https" and bool(landing.hostname),
                      cfg.lien_landing or "LIEN_LANDING manquant"))
        out.append(_c("Lecture des réponses (IMAP)", bool(cfg.imap_hote),
                      cfg.imap_hote or "Sans IMAP, marquez à la main les prospects qui répondent", bloquant=False))

        # --- DNS : SPF, DKIM, DMARC ---
        if verifier_dns and cfg.domaine_envoi:
            if not dns.disponible():
                out.append(_c("DNS (SPF, DKIM, DMARC)", False, "Commande dig introuvable : vérifiez à la main", bloquant=False))
            else:
                d = cfg.domaine_envoi
                ds = cfg.spf_domaine or d
                spf = [t for t in (dns.txt(ds) or []) if t.lower().startswith("v=spf1")]
                out.append(_c("SPF", len(spf) == 1, f"{ds} : {spf[0]}" if len(spf) == 1 else
                              (f"Plusieurs SPF sur {ds} : il n'en faut qu'un" if spf else f"Aucun TXT v=spf1 sur {ds}")))
                dmarc = [t for t in (dns.txt("_dmarc." + d) or []) if t.lower().startswith("v=dmarc1")]
                out.append(_c("DMARC", bool(dmarc), dmarc[0] if dmarc else f"Aucun TXT v=DMARC1 sur _dmarc.{d}"))
                if cfg.dkim_selecteur:
                    nom = f"{cfg.dkim_selecteur}._domainkey.{d}"
                    dkim = [t for t in (dns.txt(nom) or []) if "p=" in t]
                    out.append(_c("DKIM", bool(dkim), f"Clé trouvée sur {nom}" if dkim else f"Aucune clé DKIM sur {nom}"))
                else:
                    out.append(_c("DKIM", False, "Renseignez DKIM_SELECTEUR (donné par votre service d'envoi)"))

    # --- Connexion SMTP réelle (identifiants) ---
    if tester_smtp and expediteur is not None and not manquants:
        r = expediteur.tester_connexion()
        out.append(_c("Connexion au serveur SMTP", r.ok, "Identifiants acceptés" if r.ok else f"{r.code} {r.detail}"))
    return out


def bloquants(controles: list) -> list:
    return [f"{c['nom']} : {c['detail']}" for c in controles if not c["ok"] and c["bloquant"]]
