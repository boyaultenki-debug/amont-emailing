"""Moteurs d'envoi : SMTP réel et simulation. Classement des erreurs SMTP.

Catégories de résultat :
  ok          envoyé
  temporaire  4xx, coupure réseau : on réessaie plus tard
  invalide    5xx sur le destinataire (adresse inexistante…) : jamais réessayé, liste de suppression
  bloque      refus de politique (5.7.x, 554) : problème de délivrabilité, la campagne s'arrête
  fatal       identifiants ou expéditeur refusés : tout s'arrête
"""
from __future__ import annotations

import re
import smtplib
import ssl
from dataclasses import dataclass

CODE_ETENDU = re.compile(rb"\b([245])\.(\d{1,3})\.(\d{1,3})\b")


@dataclass
class Resultat:
    categorie: str
    code: str = ""
    detail: str = ""
    message_id: str = ""

    @property
    def ok(self) -> bool:
        return self.categorie == "ok"


def _texte(x) -> bytes:
    if isinstance(x, bytes):
        return x
    return str(x or "").encode("utf-8", "replace")


def _code(code: int, texte: bytes) -> str:
    m = CODE_ETENDU.search(texte or b"")
    return f"{code} {m.group(0).decode()}" if m else str(code)


def _selon_code(code: int, texte) -> Resultat:
    texte = _texte(texte)
    c = _code(code, texte)
    detail = texte.decode("utf-8", "replace")[:300]
    if 400 <= code < 500:
        return Resultat("temporaire", c, detail)
    m = CODE_ETENDU.search(texte)
    if (m and m.group(2) == b"7") or code == 554:
        return Resultat("bloque", c, detail)
    return Resultat("invalide", c, detail)


def classer(exc: BaseException) -> Resultat:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return Resultat("fatal", _code(exc.smtp_code, _texte(exc.smtp_error)), "Identifiants SMTP refusés")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        code, texte = next(iter(exc.recipients.values()))
        return _selon_code(code, texte)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        if 400 <= exc.smtp_code < 500:
            return Resultat("temporaire", _code(exc.smtp_code, _texte(exc.smtp_error)), "Expéditeur refusé (temporaire)")
        return Resultat("fatal", _code(exc.smtp_code, _texte(exc.smtp_error)),
                        "Adresse d'expédition refusée : " + _texte(exc.smtp_error).decode("utf-8", "replace")[:200])
    if isinstance(exc, smtplib.SMTPConnectError):
        return Resultat("temporaire", "CONNEXION", f"Connexion refusée ({exc.smtp_code})")
    if isinstance(exc, smtplib.SMTPResponseException):
        return _selon_code(exc.smtp_code, exc.smtp_error)
    if isinstance(exc, (smtplib.SMTPServerDisconnected, OSError)):
        return Resultat("temporaire", "CONNEXION", f"{type(exc).__name__} : {exc}"[:300])
    if isinstance(exc, smtplib.SMTPException):
        return Resultat("temporaire", "SMTP", str(exc)[:300])
    return Resultat("temporaire", "INCONNU", f"{type(exc).__name__} : {exc}"[:300])


class ExpediteurSMTP:
    """Une connexion par message : avec 2 à 4 minutes entre deux envois, la garder ouverte ne sert à rien."""

    def __init__(self, cfg, delai_s: int = 30):
        self.cfg = cfg
        self.delai_s = delai_s

    def _connexion(self):
        cfg = self.cfg
        ctx = ssl.create_default_context()
        if cfg.smtp_securite == "ssl":
            s = smtplib.SMTP_SSL(cfg.smtp_hote, cfg.smtp_port, timeout=self.delai_s, context=ctx)
        else:
            s = smtplib.SMTP(cfg.smtp_hote, cfg.smtp_port, timeout=self.delai_s)
            s.ehlo()
            if cfg.smtp_securite == "starttls":
                s.starttls(context=ctx)
                s.ehlo()
        if cfg.smtp_utilisateur:
            s.login(cfg.smtp_utilisateur, cfg.smtp_mot_de_passe)
        return s

    def tester_connexion(self) -> Resultat:
        try:
            s = self._connexion()
            s.quit()
            return Resultat("ok")
        except Exception as e:      # noqa: BLE001
            return classer(e)

    def envoyer(self, msg, destinataire: str) -> Resultat:
        if msg.get("Cc") or msg.get("Bcc") or msg.get("To") != destinataire:
            raise ValueError("Un message = un seul destinataire, sans copie.")
        try:
            s = self._connexion()
            try:
                s.send_message(msg, from_addr=self.cfg.adresse_retour or self.cfg.expediteur_email,
                               to_addrs=[destinataire])
            finally:
                try:
                    s.quit()
                except Exception:   # noqa: BLE001
                    pass
        except Exception as e:      # noqa: BLE001
            return classer(e)
        return Resultat("ok", "250", "", msg["Message-ID"])


class ExpediteurSimulation:
    """N'envoie rien. Sert au dry-run et aux tests (on peut programmer des erreurs par adresse)."""

    def __init__(self, scenario: dict | None = None):
        self.envoyes: list = []
        self.scenario = scenario or {}

    def tester_connexion(self) -> Resultat:
        return Resultat("ok")

    def envoyer(self, msg, destinataire: str) -> Resultat:
        if msg.get("Cc") or msg.get("Bcc") or msg.get("To") != destinataire:
            raise ValueError("Un message = un seul destinataire, sans copie.")
        self.envoyes.append((destinataire, msg))
        prevu = self.scenario.get(destinataire)
        if isinstance(prevu, list):
            prevu = prevu.pop(0) if prevu else None
        if isinstance(prevu, BaseException):
            return classer(prevu)
        if isinstance(prevu, Resultat):
            return prevu
        return Resultat("ok", "250", "", msg["Message-ID"])
