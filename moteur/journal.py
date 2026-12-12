"""Journal sent_log.csv : une ligne par changement de statut d'un envoi (ouvrable dans Excel)."""
from __future__ import annotations

import csv
import threading
from pathlib import Path

COLONNES = ["id_prospect", "entreprise", "email", "date_envoi", "type_email", "statut",
            "code_erreur", "message_id", "campagne", "mode"]
STATUTS = {"envoye": "envoyé", "echoue": "échoué", "en_attente": "en attente", "incertain": "incertain"}


class Journal:
    def __init__(self, chemin, fuseau=None):
        self.chemin = Path(chemin) if chemin else None
        self.fuseau = fuseau
        self._verrou = threading.Lock()

    def ecrire(self, *, prospect: dict, email: str, quand, etape: int, statut: str,
               code: str = "", message_id: str = "", campagne: str = "", mode: str = "reel") -> None:
        if self.chemin is None:
            return
        ligne = {
            "id_prospect": prospect.get("id", ""),
            "entreprise": prospect.get("entreprise", ""),
            "email": email,
            "date_envoi": (quand.astimezone(self.fuseau) if self.fuseau else quand).strftime("%Y-%m-%d %H:%M:%S"),
            "type_email": "initial" if etape == 1 else "relance",
            "statut": STATUTS.get(statut, statut),
            "code_erreur": code,
            "message_id": message_id,
            "campagne": campagne,
            "mode": "réel" if mode == "reel" else "test",
        }
        with self._verrou:
            nouveau = not self.chemin.exists() or self.chemin.stat().st_size == 0
            self.chemin.parent.mkdir(parents=True, exist_ok=True)
            with self.chemin.open("a", newline="", encoding="utf-8-sig" if nouveau else "utf-8") as f:
                w = csv.DictWriter(f, fieldnames=COLONNES, delimiter=";")
                if nouveau:
                    w.writeheader()
                w.writerow(ligne)

    def lire(self, limite: int = 500) -> list:
        if self.chemin is None or not self.chemin.exists():
            return []
        with self.chemin.open(encoding="utf-8-sig", newline="") as f:
            lignes = list(csv.DictReader(f, delimiter=";"))
        return lignes[-limite:][::-1]
