"""Personnalisation des messages et rendu HTML responsive + texte brut.

Les gabarits sont écrits en texte simple avec des variables {{entreprise}}, {{prenom}}…
Le HTML est généré à partir du texte : les deux versions disent toujours la même chose.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

VARIABLES = ("salutation", "prenom", "entreprise", "ville", "metier", "message_perso", "lien_landing", "expediteur")
MOTIF = re.compile(r"\{\{\s*([a-zA-Z_]+)\s*\}\}")
URL = re.compile(r"https?://[^\s<>\"']+")
ACCENT = "#C2451F"
POLICE = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"


@dataclass(frozen=True)
class Rendu:
    objet: str
    texte: str
    html: str


def variables_inconnues(*gabarits: str) -> list:
    trouvees = {m.group(1) for g in gabarits for m in MOTIF.finditer(g or "")}
    return sorted(trouvees - set(VARIABLES))


def remplir(gabarit: str, ctx: dict) -> str:
    return MOTIF.sub(lambda m: str(ctx.get(m.group(1), "")), gabarit or "")


def contexte(cfg, prospect: dict, campagne: dict) -> dict:
    prenom = (prospect.get("prenom") or "").strip()
    ctx = {
        "prenom": prenom,
        "entreprise": (prospect.get("entreprise") or "").strip(),
        "ville": (prospect.get("ville") or "").strip(),
        "metier": (prospect.get("metier") or "").strip(),
        "salutation": f"Bonjour {prenom}," if prenom else "Bonjour,",
        "lien_landing": cfg.lien_landing,
        "expediteur": cfg.expediteur_nom,
    }
    perso = (prospect.get("message_perso") or "").strip() or (campagne.get("message_defaut") or "")
    ctx["message_perso"] = remplir(perso.replace("{{message_perso}}", ""), ctx).strip()
    return ctx


def paragraphes(texte: str) -> list:
    return [p.strip() for p in re.split(r"\n\s*\n", (texte or "").replace("\r\n", "\n")) if p.strip()]


def _lien_html(url_echappee: str) -> str:
    fin = ""
    while url_echappee and url_echappee[-1] in ".,;:!?)":
        fin = url_echappee[-1] + fin
        url_echappee = url_echappee[:-1]
    return f'<a href="{url_echappee}" style="color:{ACCENT};text-decoration:underline;">{url_echappee}</a>{fin}'


def _bouton(cfg) -> str:
    url = html.escape(cfg.lien_landing, quote=True)
    libelle = html.escape(cfg.libelle_bouton)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:4px 0 20px;">'
        f'<tr><td style="background:{ACCENT};border-radius:6px;">'
        f'<a href="{url}" style="display:inline-block;padding:12px 22px;font-family:{POLICE};font-size:16px;'
        f'font-weight:600;color:#ffffff;text-decoration:none;">{libelle}</a>'
        "</td></tr></table>"
    )


def paragraphe_html(p: str, cfg) -> str:
    if cfg.lien_landing and p.strip() == cfg.lien_landing:
        return _bouton(cfg)
    t = html.escape(p, quote=True)
    t = URL.sub(lambda m: _lien_html(m.group(0)), t)
    t = t.replace("\n", "<br>")
    return f'<p style="margin:0 0 16px;">{t}</p>'


def _identite(cfg) -> str:
    morceaux = [cfg.societe_raison_sociale, f"SIREN {cfg.societe_siren}" if cfg.societe_siren else "", cfg.societe_adresse]
    return " · ".join(m for m in morceaux if m)


def _origine(prospect: dict) -> str:
    entreprise = (prospect.get("entreprise") or "").strip() or "votre entreprise"
    source = (prospect.get("source") or "").strip()
    ou = f"dans un annuaire public ({source})" if source else "dans un annuaire professionnel public"
    return (f"Vous recevez ce message car {entreprise} figure {ou} et que notre service "
            f"concerne votre activité professionnelle.")


def pied_texte(cfg, prospect: dict, lien_desinscription: str) -> str:
    lignes = ["—", _identite(cfg)]
    if cfg.societe_contact:
        lignes.append(f"Contact : {cfg.societe_contact}")
    lignes.append(_origine(prospect))
    lignes.append(f"Pour ne plus recevoir nos messages : {lien_desinscription} (ou répondez simplement « STOP »).")
    if cfg.lien_confidentialite:
        lignes.append(f"Vos données et vos droits : {cfg.lien_confidentialite}")
    elif cfg.societe_contact:
        lignes.append(f"Pour accéder à vos données ou les faire supprimer : {cfg.societe_contact}")
    return "\n".join(l for l in lignes if l)


def pied_html(cfg, prospect: dict, lien_desinscription: str) -> str:
    e = html.escape
    lien = e(lien_desinscription, quote=True)
    lignes = []
    if _identite(cfg):
        lignes.append(e(_identite(cfg)))
    if cfg.societe_contact:
        lignes.append("Contact : " + e(cfg.societe_contact))
    lignes.append(e(_origine(prospect)))
    lignes.append(f'<a href="{lien}" style="color:#6b6b6b;text-decoration:underline;">Ne plus recevoir nos messages</a>'
                  " (ou répondez simplement « STOP »).")
    if cfg.lien_confidentialite:
        conf = e(cfg.lien_confidentialite, quote=True)
        lignes.append(f'<a href="{conf}" style="color:#6b6b6b;text-decoration:underline;">Vos données et vos droits</a>')
    elif cfg.societe_contact:
        lignes.append("Pour accéder à vos données ou les faire supprimer : " + e(cfg.societe_contact))
    return "<br>".join(lignes)


def page_html(objet: str, corps: str, pied: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light">
<title>{html.escape(objet)}</title>
</head>
<body style="margin:0;padding:0;background:#f4f4f2;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f4f4f2;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border-radius:8px;">
<tr><td style="padding:32px 28px 16px;font-family:{POLICE};font-size:16px;line-height:1.55;color:#1f1f1f;">
{corps}
</td></tr>
</table>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;">
<tr><td style="padding:16px 28px;font-family:{POLICE};font-size:12px;line-height:1.5;color:#6b6b6b;">
{pied}
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def rendre(cfg, prospect: dict, campagne: dict, etape: int, lien_desinscription: str) -> Rendu:
    ctx = contexte(cfg, prospect, campagne)
    objet_g = campagne["objet1"] if etape == 1 else campagne["objet2"]
    corps_g = campagne["corps1"] if etape == 1 else campagne["corps2"]
    objet = " ".join(remplir(objet_g, ctx).split())     # une seule ligne (pas d'injection d'en-tête)
    paras = paragraphes(remplir(corps_g, ctx))
    texte = "\n\n".join(paras) + "\n\n" + pied_texte(cfg, prospect, lien_desinscription) + "\n"
    corps = "\n".join(paragraphe_html(p, cfg) for p in paras)
    return Rendu(objet, texte, page_html(objet, corps, pied_html(cfg, prospect, lien_desinscription)))
