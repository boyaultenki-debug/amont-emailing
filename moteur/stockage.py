"""Base SQLite persistante : prospects, campagnes, envois, liste de suppression, réponses.

C'est elle qui garantit qu'aucun email n'est renvoyé après un redémarrage :
chaque envoi est réservé (statut « en_cours ») AVANT de parler au serveur SMTP,
et un index unique interdit deux envois réels de la même étape au même prospect.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

from .outils import iso, maintenant

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS prospects (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  cle           TEXT NOT NULL UNIQUE,      -- place_id Google, sinon email, sinon nom|ville
  entreprise    TEXT NOT NULL,
  prenom        TEXT NOT NULL DEFAULT '',
  email         TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
  ville         TEXT NOT NULL DEFAULT '',
  metier        TEXT NOT NULL DEFAULT '',
  type          TEXT NOT NULL DEFAULT '',
  site          TEXT NOT NULL DEFAULT '',
  message_perso TEXT NOT NULL DEFAULT '',
  source        TEXT NOT NULL DEFAULT '',
  statut        TEXT NOT NULL DEFAULT 'actif' CHECK (statut IN ('actif', 'repondu', 'invalide')),
  note_statut   TEXT NOT NULL DEFAULT '',
  cree_le       TEXT NOT NULL,
  maj_le        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS prospects_email_unique ON prospects (email) WHERE email <> '';

CREATE TABLE IF NOT EXISTS campagnes (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  nom                 TEXT NOT NULL UNIQUE,
  objet1              TEXT NOT NULL,
  corps1              TEXT NOT NULL,
  objet2              TEXT NOT NULL DEFAULT '',
  corps2              TEXT NOT NULL DEFAULT '',
  message_defaut      TEXT NOT NULL DEFAULT '',
  delai_relance_jours INTEGER NOT NULL DEFAULT 4,
  filtre              TEXT NOT NULL DEFAULT '{}',
  statut              TEXT NOT NULL DEFAULT 'brouillon' CHECK (statut IN
                        ('brouillon', 'programmee', 'en_cours', 'en_pause', 'interrompue',
                         'arretee', 'terminee', 'annulee')),
  envoi_prevu_le      TEXT,
  confirmee_le        TEXT,
  motif               TEXT NOT NULL DEFAULT '',
  cree_le             TEXT NOT NULL,
  maj_le              TEXT NOT NULL
);

-- Liste des prospects figée au moment de la programmation
CREATE TABLE IF NOT EXISTS campagne_prospects (
  campagne_id INTEGER NOT NULL REFERENCES campagnes (id) ON DELETE CASCADE,
  prospect_id INTEGER NOT NULL REFERENCES prospects (id) ON DELETE CASCADE,
  PRIMARY KEY (campagne_id, prospect_id)
);

CREATE TABLE IF NOT EXISTS envois (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  campagne_id         INTEGER NOT NULL REFERENCES campagnes (id) ON DELETE CASCADE,
  prospect_id         INTEGER NOT NULL REFERENCES prospects (id) ON DELETE CASCADE,
  etape               INTEGER NOT NULL CHECK (etape IN (1, 2)),
  mode                TEXT NOT NULL CHECK (mode IN ('reel', 'test')),
  destinataire        TEXT NOT NULL,
  statut              TEXT NOT NULL CHECK (statut IN ('en_cours', 'envoye', 'echoue', 'en_attente', 'incertain')),
  tentatives          INTEGER NOT NULL DEFAULT 0,
  prochaine_tentative TEXT,
  message_id          TEXT NOT NULL DEFAULT '',
  code_erreur         TEXT NOT NULL DEFAULT '',
  erreur              TEXT NOT NULL DEFAULT '',
  objet               TEXT NOT NULL DEFAULT '',
  cree_le             TEXT NOT NULL,
  envoye_le           TEXT
);
-- Anti-doublon : un seul envoi réel par (campagne, prospect, étape), même après un crash
CREATE UNIQUE INDEX IF NOT EXISTS envois_unique_reel ON envois (campagne_id, prospect_id, etape) WHERE mode = 'reel';
CREATE INDEX IF NOT EXISTS envois_message_id ON envois (message_id);

-- Chaque tentative SMTP (quota du jour, taux d'erreur)
CREATE TABLE IF NOT EXISTS tentatives (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  envoi_id    INTEGER,
  campagne_id INTEGER,
  mode        TEXT NOT NULL,
  quand       TEXT NOT NULL,
  resultat    TEXT NOT NULL,     -- ok, temporaire, invalide, bloque, fatal, rebond
  code        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS tentatives_quand ON tentatives (quand);

-- Liste de suppression : une adresse présente ici ne reçoit plus jamais rien
CREATE TABLE IF NOT EXISTS suppression (
  email   TEXT PRIMARY KEY COLLATE NOCASE,
  motif   TEXT NOT NULL,          -- desinscription, reponse_stop, invalide, manuel
  source  TEXT NOT NULL DEFAULT '',
  cree_le TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reponses (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id  TEXT UNIQUE,
  prospect_id INTEGER,
  email       TEXT NOT NULL DEFAULT '',
  type        TEXT NOT NULL,      -- reponse, stop, rebond, auto, inconnu
  extrait     TEXT NOT NULL DEFAULT '',
  recu_le     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS etat (cle TEXT PRIMARY KEY, valeur TEXT);

CREATE TABLE IF NOT EXISTS evenements (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  quand       TEXT NOT NULL,
  niveau      TEXT NOT NULL,
  campagne_id INTEGER,
  message     TEXT NOT NULL
);

-- ===== Prospection automatique =====
-- Une exécution du pipeline (métier + zone + nombre)
CREATE TABLE IF NOT EXISTS recherches (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  criteres    TEXT NOT NULL,                -- JSON : metiers, zone, nombre, type, source, offre
  statut      TEXT NOT NULL DEFAULT 'en_cours' CHECK (statut IN ('en_cours', 'terminee', 'interrompue', 'erreur', 'annulee')),
  progression TEXT NOT NULL DEFAULT '{}',   -- JSON (compteurs, étape en cours)
  resultat    TEXT NOT NULL DEFAULT '{}',
  erreur      TEXT NOT NULL DEFAULT '',
  campagne_id INTEGER,
  cree_le     TEXT NOT NULL,
  fini_le     TEXT
);

-- Toutes les adresses repérées pour une entreprise, avec leur source et leur fiabilité
CREATE TABLE IF NOT EXISTS emails_trouves (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  prospect_id INTEGER NOT NULL REFERENCES prospects (id) ON DELETE CASCADE,
  email       TEXT NOT NULL COLLATE NOCASE,
  source      TEXT NOT NULL,                -- URL de la page, ou « OpenStreetMap »
  confiance   INTEGER NOT NULL,             -- 0 à 100
  notes       TEXT NOT NULL DEFAULT '',
  retenu      INTEGER NOT NULL DEFAULT 0,
  cree_le     TEXT NOT NULL,
  UNIQUE (prospect_id, email)
);

-- Cache des analyses IA : une même entrée (faits + offre + prompt + modèle) n'est jamais payée deux fois
CREATE TABLE IF NOT EXISTS analyses (
  cle         TEXT PRIMARY KEY,
  prospect_id INTEGER,
  fournisseur TEXT NOT NULL,
  modele      TEXT NOT NULL,
  donnees     TEXT NOT NULL,                -- JSON renvoyé par l'IA
  jetons_entree INTEGER NOT NULL DEFAULT 0,
  jetons_sortie INTEGER NOT NULL DEFAULT 0,
  cout_usd    REAL NOT NULL DEFAULT 0,
  cree_le     TEXT NOT NULL
);

-- Email personnalisé (1 + relance) de chaque prospect, à valider avant tout envoi
CREATE TABLE IF NOT EXISTS messages (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  prospect_id   INTEGER NOT NULL UNIQUE REFERENCES prospects (id) ON DELETE CASCADE,
  analyse_cle   TEXT NOT NULL DEFAULT '',
  objet1        TEXT NOT NULL,
  corps1        TEXT NOT NULL,
  objet2        TEXT NOT NULL DEFAULT '',
  corps2        TEXT NOT NULL DEFAULT '',
  statut        TEXT NOT NULL DEFAULT 'en_attente' CHECK (statut IN ('en_attente', 'valide', 'rejete')),
  avertissements TEXT NOT NULL DEFAULT '[]',
  modifie       INTEGER NOT NULL DEFAULT 0,
  valide_le     TEXT,
  cree_le       TEXT NOT NULL,
  maj_le        TEXT NOT NULL
);

-- Pages déjà visitées (faits extraits, pas le HTML brut) : pas de deuxième visite avant expiration
CREATE TABLE IF NOT EXISTS cache_pages (
  url        TEXT PRIMARY KEY,
  statut     INTEGER NOT NULL,
  donnees    TEXT NOT NULL,
  recupere_le TEXT NOT NULL
);
"""

# Colonnes ajoutées après la première version : ajoutées en place, sans toucher aux données existantes
MIGRATIONS = {
    "prospects": {
        "telephone": "TEXT NOT NULL DEFAULT ''",
        "adresse": "TEXT NOT NULL DEFAULT ''",
        "page_contact": "TEXT NOT NULL DEFAULT ''",
        "description": "TEXT NOT NULL DEFAULT ''",
        "site_domaine": "TEXT NOT NULL DEFAULT ''",
        "email_source": "TEXT NOT NULL DEFAULT ''",
        "email_confiance": "INTEGER",
        "etape_pipeline": "TEXT NOT NULL DEFAULT ''",
        "recherche_id": "INTEGER",
        "faits": "TEXT NOT NULL DEFAULT ''",
        "analyse": "TEXT NOT NULL DEFAULT ''",
    },
    "campagnes": {
        "contenu": "TEXT NOT NULL DEFAULT 'modele'",     # modele | ia
    },
}
INDEX_APRES_MIGRATION = """
CREATE INDEX IF NOT EXISTS prospects_site_domaine ON prospects (site_domaine) WHERE site_domaine <> '';
CREATE INDEX IF NOT EXISTS prospects_telephone ON prospects (telephone) WHERE telephone <> '';
CREATE INDEX IF NOT EXISTS prospects_recherche ON prospects (recherche_id);
"""


class Base:
    def __init__(self, chemin):
        self.chemin = str(chemin)
        self._local = threading.local()
        self._verrou = threading.RLock()
        self._toutes: list = []
        self.conn().executescript(SCHEMA)
        self._migrer()

    def _migrer(self) -> None:
        c = self.conn()
        for table, colonnes in MIGRATIONS.items():
            existantes = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            for nom, definition in colonnes.items():
                if nom not in existantes:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {nom} {definition}")
        c.executescript(INDEX_APRES_MIGRATION)

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.chemin, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("PRAGMA busy_timeout = 30000")
            self._local.c = c
            self._toutes.append(c)
        return c

    @contextmanager
    def tx(self):
        c = self.conn()
        with self._verrou:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            else:
                c.execute("COMMIT")

    def q(self, sql: str, params=()) -> list:
        return [dict(r) for r in self.conn().execute(sql, params).fetchall()]

    def q1(self, sql: str, params=()):
        r = self.conn().execute(sql, params).fetchone()
        return dict(r) if r else None

    def ex(self, sql: str, params=()) -> int:
        """Exécute une écriture et renvoie le nombre de lignes touchées."""
        with self.tx() as c:
            return c.execute(sql, params).rowcount

    def inserer(self, sql: str, params=()) -> int:
        """Exécute un INSERT et renvoie l'identifiant créé."""
        with self.tx() as c:
            return c.execute(sql, params).lastrowid

    def copier_vers(self, chemin: str) -> None:
        dest = sqlite3.connect(chemin)
        try:
            self.conn().backup(dest)
        finally:
            dest.close()

    def fermer(self) -> None:
        for c in self._toutes:
            try:
                c.close()
            except Exception:
                pass
        self._toutes.clear()
        self._local = threading.local()

    # --- état clé / valeur ---
    def etat_get(self, cle: str, defaut=None):
        r = self.q1("SELECT valeur FROM etat WHERE cle = ?", (cle,))
        return r["valeur"] if r else defaut

    def etat_set(self, cle: str, valeur) -> None:
        self.ex("INSERT INTO etat (cle, valeur) VALUES (?, ?) ON CONFLICT (cle) DO UPDATE SET valeur = excluded.valeur",
                (cle, valeur))

    # --- événements (fil d'activité de l'interface) ---
    def evenement(self, message: str, niveau: str = "info", campagne_id=None, quand=None) -> None:
        self.ex("INSERT INTO evenements (quand, niveau, campagne_id, message) VALUES (?, ?, ?, ?)",
                (iso(quand or maintenant()), niveau, campagne_id, message))

    # --- liste de suppression ---
    def est_supprime(self, email: str) -> bool:
        return bool(email) and self.q1("SELECT 1 FROM suppression WHERE email = ?", (email,)) is not None

    def supprimer_email(self, email: str, motif: str, source: str = "", quand=None) -> bool:
        if not email:
            return False
        with self.tx() as c:
            cur = c.execute("INSERT OR IGNORE INTO suppression (email, motif, source, cree_le) VALUES (?, ?, ?, ?)",
                            (email.strip().lower(), motif, source, iso(quand or maintenant())))
            return cur.rowcount > 0
