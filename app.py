"""Lance l'application d'emailing B2B.

    cd "SAAS Alertes Chantiers/emailing"
    python3 app.py                 # ouvre http://127.0.0.1:8765 dans le navigateur
    python3 app.py --sans-navigateur

Aucun email réel ne part sans une campagne programmée ET confirmée dans l'interface.
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "web"))

from moteur import boite, config, controles, pipeline            # noqa: E402
from moteur.envoi import ExpediteurSMTP                           # noqa: E402
from moteur.journal import Journal                                 # noqa: E402
from moteur.planificateur import Moteur                            # noqa: E402
from moteur.stockage import Base                                   # noqa: E402
from serveur import Application, demarrer                          # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Moteur d'emailing B2B")
    parser.add_argument("--sans-navigateur", action="store_true", help="ne pas ouvrir le navigateur")
    args = parser.parse_args()

    cfg = config.charger()
    donnees = Path(cfg.dossier_donnees)
    donnees.mkdir(parents=True, exist_ok=True)
    base = Base(donnees / "emailing.sqlite3")
    journal = Journal(donnees / "sent_log.csv", cfg.tz)
    expediteur = ExpediteurSMTP(cfg)

    def problemes_reel():
        return controles.bloquants(controles.verifier(cfg, "reel", expediteur))

    releve = (lambda now: boite.relever(base, cfg, now)) if cfg.imap_hote else None
    moteur = Moteur(base, cfg, expediteur, journal, verifier=problemes_reel, boite=releve)
    moteur.demarrage()
    pipeline.au_demarrage(base)         # une prospection coupée par l'arrêt est marquée « interrompue »

    app = Application(cfg, base, moteur, journal, expediteur)
    try:
        demarrer(app)
    except OSError as e:
        sys.exit(f"Impossible d'ouvrir les ports {cfg.port_admin} / {cfg.port_desinscription} ({e}). "
                 "L'application tourne peut-être déjà : http://127.0.0.1:%d/" % cfg.port_admin)
    arret = threading.Event()
    threading.Thread(target=moteur.boucle, args=(arret,), daemon=True).start()

    url = f"http://127.0.0.1:{cfg.port_admin}/"
    print(f"Interface : {url}")
    print(f"Désinscription (à exposer en HTTPS) : http://{cfg.hote_desinscription}:{cfg.port_desinscription}/desinscription")
    print("Ctrl+C pour arrêter. Les campagnes en cours reprendront sur un clic « Reprendre ».")
    if not args.sans_navigateur:
        webbrowser.open(url)

    signal.signal(signal.SIGTERM, lambda *_: arret.set())
    try:
        while not arret.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    arret.set()
    print("\nArrêt.")


if __name__ == "__main__":
    main()
