"""Prospection automatique en ligne de commande (la même chose que la page « Prospection auto »).

    cd "SAAS Alertes Chantiers/emailing"

    # Voir ce que donnerait une recherche, sans rien enregistrer ni rien dépenser :
    python3 prospecter.py --dry-run --metier plombier --zone Grenoble --nombre 10

    # Rechercher, collecter, analyser et rédiger (aucun envoi) :
    python3 prospecter.py --auto-prospect --metier "plombier, chauffagiste" --zone 38 --nombre 30

    # Idem + création d'une campagne « emails IA » en brouillon :
    python3 prospecter.py --auto-campaign --metier électricien --zone "Isère" --nombre 40

    # Relire et valider les emails générés, un par un :
    python3 prospecter.py --review

Aucun email n'est envoyé par ce script. L'envoi réel se programme dans l'interface (python3 app.py),
après validation des emails, avec la confirmation par le nom de la campagne.
"""
from __future__ import annotations

import argparse
import json
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from moteur import config, ia, pipeline, redaction       # noqa: E402
from moteur.stockage import Base                           # noqa: E402


def afficher_progression(msg: str) -> None:
    print("  ·", msg, flush=True)


def resume(prog: dict) -> None:
    print(f"\nZone : {prog.get('zone')} · source : {prog.get('source')} · IA : {prog.get('modele')}")
    print(f"Entreprises trouvées : {prog['candidats']}  (doublons écartés : {prog['doublons']}, fermées : {prog['fermes']}, "
          f"hors critère : {prog['hors_type']})")
    print(f"Traitées : {prog['traites']} · sites visités : {prog['sites_visites']} · requêtes web : {prog.get('requetes_web', 0)}")
    print(f"Adresse fiable : {prog['emails']} · sans adresse fiable : {prog['sans_email']}")
    print(f"Analyses IA : {prog['analyses']} (dont {prog['depuis_cache']} depuis le cache, {prog['erreurs_ia']} erreur(s)) · "
          f"coût IA : {prog['cout_ia_usd']:.4f} $")
    print(f"À valider : {prog['a_valider']} · validés automatiquement : {prog['valides_auto']}")


def revue(base, cfg) -> None:
    a_voir = redaction.lister(base, "en_attente")
    if not a_voir:
        print("Aucun email en attente de validation.")
        return
    print(f"{len(a_voir)} email(s) à relire. [v] valider  [r] rejeter  [s] passer  [q] quitter\n")
    for i, m in enumerate(a_voir, 1):
        a = m["analyse"]
        print("=" * 78)
        print(f"{i}/{len(a_voir)} · {m['entreprise']} · {m['ville']} · {m['email']} (fiabilité {m['email_confiance']}/100)")
        print(f"Source de l'adresse : {m['email_source']}")
        if a:
            print(f"Activité : {a.get('activite')}\nOpportunité : {(a.get('angle') or {}).get('resume')} — {(a.get('angle') or {}).get('justification')}")
            for o in a.get("observations") or []:
                print(f"  - {o.get('fait')}  [preuve : {o.get('preuve')}]")
        for av in m["avertissements"]:
            print(f"  ⚠ {av}")
        print(f"\nObjet : {m['objet1']}\n")
        print(textwrap.indent(redaction.envelopper(m["corps1"]), "  "))
        print(f"\n--- Relance · Objet : {m['objet2']}\n")
        print(textwrap.indent(redaction.envelopper(m["corps2"]), "  "))
        while True:
            choix = input("\n[v/r/s/q] ? ").strip().lower()
            if choix in ("v", "r", "s", "q"):
                break
        if choix == "q":
            return
        if choix == "v":
            try:
                redaction.changer_statut(base, m["id"], "valide")
                print("→ validé")
            except ValueError as e:
                print(f"→ impossible : {e}")
        elif choix == "r":
            redaction.changer_statut(base, m["id"], "rejete")
            print("→ rejeté (ne sera jamais envoyé)")


def main() -> None:
    p = argparse.ArgumentParser(description="Prospection automatique (recherche, collecte, IA). N'envoie aucun email.",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--auto-prospect", action="store_true", help="rechercher + collecter + analyser + rédiger (sans envoi)")
    mode.add_argument("--auto-campaign", action="store_true", help="idem + campagne « emails IA » en brouillon")
    mode.add_argument("--review", action="store_true", help="relire et valider les emails générés")
    mode.add_argument("--dry-run", action="store_true", help="tout simuler : rien n'est enregistré, IA factice, aucun coût")
    p.add_argument("--metier", help="un ou plusieurs métiers, séparés par des virgules")
    p.add_argument("--zone", help="ville, code postal, numéro de département ou « région Auvergne-Rhône-Alpes »")
    p.add_argument("--nombre", type=int, default=20, help="nombre d'entreprises avec un email prêt (défaut 20)")
    p.add_argument("--type", default="tous", choices=pipeline.TYPES, help="tous | avec_site | sans_site")
    p.add_argument("--source", default=None, choices=("osm", "apify"), help="osm (gratuit, défaut) ou apify (payant)")
    p.add_argument("--offre", default=None, help="votre offre en une ou deux phrases (sinon OFFRE_DESCRIPTION)")
    p.add_argument("--json", action="store_true", help="résultat brut en JSON")
    a = p.parse_args()

    cfg = config.charger()
    Path(cfg.dossier_donnees).mkdir(parents=True, exist_ok=True)
    base = Base(Path(cfg.dossier_donnees) / "emailing.sqlite3")
    try:
        if a.review:
            return revue(base, cfg)
        donnees = {"metiers": a.metier or "", "zone": a.zone or "", "nombre": a.nombre, "type": a.type,
                   "source": a.source, "offre": a.offre, "auto_campagne": a.auto_campaign}
        if a.dry_run:
            print("DRY-RUN : visite des sources publiques en lecture seule, rien n'est enregistré, IA factice.\n")
            res = pipeline.simuler(base, cfg, donnees)
            if a.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
                return
            resume(res["progression"])
            print("\nEntreprises :")
            for e in res["entreprises"]:
                print(f"  {e['entreprise'][:38]:38} {e['ville'][:16]:16} {(e['email'] or '—')[:34]:34} "
                      f"{e['email_confiance'] or '':>3}  {e['etape_pipeline']}")
            est = res["estimation_ia"]
            print(f"\nEstimation pour la vraie exécution : {est['analyses']} analyse(s) IA avec {est['modele']} ≈ {est['cout_usd']} $"
                  f" (Apify, si choisi : ≈ {res['estimation_apify_usd']} $).")
            print(res["note"])
            return
        criteres = pipeline.normaliser_criteres(donnees, cfg)
        pl = pipeline.Pipeline(base, cfg, journal=afficher_progression)
        pl.fournisseur = ia.creer_fournisseur(cfg)
        if cfg.ia_fournisseur == "anthropic":
            print(f"IA : {cfg.ia_modele} · plafond {cfg.ia_budget_usd} $ par recherche "
                  f"(≈ {ia.estimer(cfg.ia_modele, criteres['nombre'])} $ pour {criteres['nombre']} analyses)")
        rid = pl.creer(criteres)
        print(f"Prospection #{rid} : {', '.join(criteres['metiers'])} · {criteres['zone']} · {criteres['nombre']} entreprises\n")
        try:
            res = pl.executer(rid, criteres)
        except KeyboardInterrupt:
            pipeline.annuler(base, rid)
            base.ex("UPDATE recherches SET statut = 'annulee' WHERE id = ?", (rid,))
            print("\nInterrompu : les entreprises déjà traitées sont conservées.")
            return
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            return
        resume(res["progression"])
        if res.get("campagne_id"):
            print(f"\nCampagne « emails IA » #{res['campagne_id']} créée en brouillon.")
        print("\nÉtape suivante : relire les emails (python3 prospecter.py --review ou page « Validation »), "
              "puis programmer l'envoi dans l'interface. Aucun email n'a été envoyé.")
    except (ValueError, ia.IAErreur) as e:
        sys.exit(f"Erreur : {e}")
    finally:
        base.fermer()


if __name__ == "__main__":
    main()
