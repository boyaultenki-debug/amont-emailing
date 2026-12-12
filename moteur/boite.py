"""Lecture de la boîte de réception (IMAP) : réponses, demandes « STOP », rebonds.

- Réponse d'un prospect          → statut « a répondu » : plus de relance.
- Réponse contenant STOP, etc.   → liste de suppression : plus jamais d'email.
- Rebond définitif (5.x.x)       → adresse en erreur + liste de suppression.
- Réponse automatique (absence)  → ignorée.
"""
from __future__ import annotations

import hashlib
import html as html_mod
import imaplib
import re
import ssl
from datetime import timedelta
from email import message_from_bytes, policy
from email.utils import parseaddr

from .outils import iso, normaliser_email, sans_accents

STOP_RE = re.compile(
    r"\b(stop|d[ée]sinscri\w*|d[ée]sabonn\w*|unsubscribe|retirez[- ]moi|supprimez[- ]moi|"
    r"ne (plus|pas) (me |nous )?(contacter|recontacter|relancer|recevoir|[ée]crire))\b", re.I)
CITATION = re.compile(r"^(le .{0,200}a [ée]crit\s*:?|on .{0,200}wrote\s*:?|-{2,}\s*(original message|message d.origine)|"
                      r"(de|from|envoy[ée]|sent)\s*:)", re.I)
MOIS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _contenu(part) -> str:
    try:
        return part.get_content()
    except Exception:   # noqa: BLE001
        brut = part.get_payload(decode=True) or b""
        return brut.decode("utf-8", "replace")


def texte_du_message(msg) -> str:
    textes, htmls = [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_filename():
            continue
        if part.get_content_type() == "text/plain":
            textes.append(_contenu(part))
        elif part.get_content_type() == "text/html":
            htmls.append(_contenu(part))
    if textes:
        return "\n".join(textes)
    brut = "\n".join(htmls)
    brut = re.sub(r"(?is)<(script|style|blockquote).*?</\1>", " ", brut)
    return html_mod.unescape(re.sub(r"<[^>]+>", "\n", brut))


def partie_nouvelle(texte: str) -> str:
    """Le texte écrit par l'expéditeur, sans la citation de notre message (qui contient « STOP »)."""
    lignes = []
    for l in texte.splitlines():
        s = l.strip()
        if s.startswith(">"):
            continue
        if CITATION.match(s):
            break
        lignes.append(l)
    return "\n".join(lignes)[:3000]


def est_rebond(msg) -> bool:
    de = (msg.get("From") or "").lower()
    if "mailer-daemon" in de or "postmaster" in de:
        return True
    return msg.get_content_type() == "multipart/report" and "delivery-status" in (msg.get("Content-Type") or "").lower()


def est_automatique(msg) -> bool:
    if (msg.get("Auto-Submitted") or "no").strip().lower() != "no":
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond"):
        return True
    if (msg.get("Precedence") or "").strip().lower() in ("auto_reply", "bulk", "junk", "list"):
        return True
    sujet = sans_accents(msg.get("Subject") or "").lower()
    return any(m in sujet for m in ("reponse automatique", "absence", "absent du bureau", "out of office",
                                    "automatic reply", "auto-reply", "autoreply", "en conge"))


def _enregistrer(base, mid, prospect_id, email, type_, extrait, now):
    base.ex("INSERT OR IGNORE INTO reponses (message_id, prospect_id, email, type, extrait, recu_le) VALUES (?, ?, ?, ?, ?, ?)",
            (mid, prospect_id, email, type_, extrait[:500], iso(now)))


def analyser(base, brut: bytes, now) -> dict:
    msg = message_from_bytes(brut, policy=policy.default)
    mid = (msg.get("Message-ID") or "").strip() or "sans-id:" + hashlib.sha1(brut).hexdigest()
    if base.q1("SELECT 1 FROM reponses WHERE message_id = ?", (mid,)):
        return {"type": "deja_traite"}

    if est_rebond(msg):
        texte = brut.decode("utf-8", "replace")
        definitif = re.search(r"Status:\s*5\.", texte, re.I) or re.search(r"Action:\s*failed", texte, re.I)
        emails = {normaliser_email(m) for m in re.findall(r"Final-Recipient:\s*rfc822;\s*<?([^\s>;]+)", texte, re.I)}
        touches = []
        if definitif:
            for e in emails:
                p = base.q1("SELECT * FROM prospects WHERE email = ?", (e,))
                if not p:
                    continue
                base.ex("UPDATE prospects SET statut = 'invalide', note_statut = 'rebond', maj_le = ? WHERE id = ?", (iso(now), p["id"]))
                base.supprimer_email(e, "invalide", "rebond", now)
                dernier = base.q1("SELECT id, campagne_id FROM envois WHERE prospect_id = ? AND mode = 'reel' ORDER BY id DESC LIMIT 1", (p["id"],))
                base.ex("INSERT INTO tentatives (envoi_id, campagne_id, mode, quand, resultat, code) VALUES (?, ?, 'reel', ?, 'rebond', 'DSN')",
                        (dernier and dernier["id"], dernier and dernier["campagne_id"], iso(now)))
                touches.append(e)
        _enregistrer(base, mid, None, ", ".join(sorted(emails)), "rebond", "", now)
        if touches:
            base.evenement("Rebond définitif : " + ", ".join(touches), "alerte")
        return {"type": "rebond", "emails": touches}

    de = normaliser_email(parseaddr(msg.get("From") or "")[1])
    if est_automatique(msg):
        _enregistrer(base, mid, None, de, "auto", msg.get("Subject") or "", now)
        return {"type": "auto"}

    prospect = None
    for ref in re.findall(r"<[^>]+>", f"{msg.get('In-Reply-To') or ''} {msg.get('References') or ''}"):
        e = base.q1("SELECT prospect_id FROM envois WHERE message_id = ? AND mode = 'reel'", (ref,))
        if e:
            prospect = base.q1("SELECT * FROM prospects WHERE id = ?", (e["prospect_id"],))
            break
    if prospect is None and de:
        prospect = base.q1("SELECT * FROM prospects WHERE email = ?", (de,))
    if prospect is None:
        _enregistrer(base, mid, None, de, "inconnu", "", now)
        return {"type": "inconnu"}

    nouveau = partie_nouvelle(texte_du_message(msg))
    if STOP_RE.search(nouveau) or STOP_RE.search(msg.get("Subject") or ""):
        for e in {prospect["email"], de} - {""}:
            base.supprimer_email(e, "reponse_stop", "réponse par email", now)
        _enregistrer(base, mid, prospect["id"], de, "stop", nouveau, now)
        base.evenement(f"{prospect['entreprise']} demande à ne plus être contacté (réponse STOP)", "info")
        return {"type": "stop", "prospect_id": prospect["id"]}

    base.ex("UPDATE prospects SET statut = 'repondu', note_statut = 'réponse reçue', maj_le = ? WHERE id = ?",
            (iso(now), prospect["id"]))
    _enregistrer(base, mid, prospect["id"], de, "reponse", nouveau, now)
    base.evenement(f"Réponse de {prospect['entreprise']} : plus de relance", "succes")
    return {"type": "reponse", "prospect_id": prospect["id"]}


def relever(base, cfg, now, jours: int = 14, maximum: int = 300) -> dict:
    depuis = now - timedelta(days=jours)
    critere = f"{depuis.day:02d}-{MOIS[depuis.month - 1]}-{depuis.year}"
    compte: dict = {}
    with imaplib.IMAP4_SSL(cfg.imap_hote, cfg.imap_port, ssl_context=ssl.create_default_context()) as M:
        M.login(cfg.imap_utilisateur, cfg.imap_mot_de_passe)
        M.select(cfg.imap_dossier, readonly=True)
        _, data = M.search(None, "SINCE", critere)
        for num in (data[0].split() if data and data[0] else [])[-maximum:]:
            _, d = M.fetch(num, "(BODY.PEEK[])")
            brut = next((x[1] for x in d if isinstance(x, tuple)), None)
            if not brut:
                continue
            t = analyser(base, brut, now)["type"]
            compte[t] = compte.get(t, 0) + 1
    return compte
