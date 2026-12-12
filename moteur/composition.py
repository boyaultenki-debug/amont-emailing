"""Construction du message MIME : texte brut + HTML, en-têtes de désinscription.

Pièces jointes (PDF) : l'architecture est prête (PieceJointe + paramètre
pieces_jointes), mais rien ne l'utilise encore. Étape suivante : stocker les
fichiers par campagne et les passer ici.
"""
from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid


@dataclass(frozen=True)
class PieceJointe:
    nom: str
    contenu: bytes
    type_mime: str = "application/pdf"


def construire(cfg, rendu, destinataire: str, lien_desinscription: str,
               en_reponse_a: str = "", pieces_jointes=()) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.expediteur_nom, cfg.expediteur_email))
    msg["To"] = destinataire          # un seul destinataire, jamais de Cc ni de Bcc
    msg["Subject"] = rendu.objet
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg.domaine_envoi or "localhost")
    if cfg.repondre_a:
        msg["Reply-To"] = cfg.repondre_a
    if en_reponse_a:                   # la relance s'affiche dans la même conversation
        msg["In-Reply-To"] = en_reponse_a
        msg["References"] = en_reponse_a
    boite_stop = cfg.repondre_a or cfg.expediteur_email
    msg["List-Unsubscribe"] = f"<{lien_desinscription}>, <mailto:{boite_stop}?subject=STOP>"
    if lien_desinscription.startswith("https://"):
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"   # RFC 8058 (Gmail, Yahoo)
    msg.set_content(rendu.texte, subtype="plain", charset="utf-8", cte="quoted-printable")
    msg.add_alternative(rendu.html, subtype="html", charset="utf-8", cte="quoted-printable")
    for pj in pieces_jointes:
        principal, secondaire = pj.type_mime.split("/", 1)
        msg.add_attachment(pj.contenu, maintype=principal, subtype=secondaire, filename=pj.nom)
    return msg
