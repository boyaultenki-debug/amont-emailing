# Emailing B2B · Alertes Chantiers

Moteur d'emailing de prospection B2B avec une interface web locale. Python 3.9+, **aucune dépendance** à installer : uniquement la bibliothèque standard.

- Séquence de 2 emails au maximum par prospect : un premier contact, puis une relance seulement s'il n'y a ni réponse ni désinscription.
- Envoi un par un, avec une pause aléatoire de 2 à 4 minutes, un quota par jour et une plage horaire.
- Lien de désinscription signé, liste de suppression persistante, réponses « STOP » détectées.
- Reprise après un arrêt sans aucun doublon. Arrêt automatique en cas de taux d'erreur anormal ou de problème de délivrabilité.
- Journal `sent_log.csv` (ouvrable dans Excel ou Numbers).

> **Aucun envoi réel n'est possible par défaut.** Un envoi réel demande une campagne *programmée* et *confirmée* (il faut retaper son nom), avec toutes les vérifications au vert.

## Démarrer

```bash
cd "SAAS Alertes Chantiers/emailing"
cp .env.example .env && chmod 600 .env    # puis remplissez .env
python3 app.py                             # ouvre http://127.0.0.1:8765
```

`python3 app.py --sans-navigateur` lance l'application sans ouvrir le navigateur. `Ctrl+C` l'arrête.

L'application doit **rester allumée** pendant une campagne, car les relances partent plusieurs jours après le premier email. Si le Mac redémarre, relancez `python3 app.py`, puis cliquez sur **Reprendre** sur la campagne. Rien ne repart tout seul, sauf si vous mettez `AUTO_REPRISE=1`.

## Utilisation (dans l'ordre)

1. **Prospects** : importez l'export de Prospecteur (`Sites WEB/prospecteur/exports/liste-appels-….csv`). Les adresses email n'y figurent pas encore : ajoutez une colonne `Email` (et `Prénom`) au CSV, ou saisissez-les directement dans le tableau. Une réimportation ne crée pas de doublon et n'écrase jamais une saisie manuelle. Les prospects au statut « Refus » ne sont pas importés.
2. **Campagnes → Nouvelle campagne** : écrivez les deux emails avec les variables `{{salutation}}`, `{{prenom}}`, `{{entreprise}}`, `{{ville}}`, `{{metier}}`, `{{message_perso}}`, `{{lien_landing}}` et `{{expediteur}}`. Choisissez ensuite les métiers et les villes ciblés.
3. **Vérifier** :
   - **Aperçu** : le rendu HTML et le texte brut pour un prospect donné.
   - **Simuler (dry-run)** : déroule toute la campagne (dates, destinataires, objets, exclusions) sur une copie de la base. Aucun email n'est envoyé.
   - **Envoyer un test** : envoie les emails à `EMAIL_TEST` uniquement, avec « [TEST] » dans l'objet. Leur lien de désinscription retire l'adresse de test, jamais le prospect.
4. **Envoi réel** : choisissez la date et l'heure, tapez le nom de la campagne et cochez la confirmation. Les vérifications sont refaites à ce moment-là, puis une nouvelle fois au départ.
5. **Suivi** : le tableau de bord, la page de la campagne, le **Journal** (export `sent_log.csv`) et les **Désinscriptions**.

| Mode demandé | Dans l'interface | Ce qui part |
|---|---|---|
| `--dry-run` | Simuler la campagne | rien |
| `--test-to` | Envoyer un test à mon adresse | uniquement `EMAIL_TEST` |
| `--send-at` | Programmer l'envoi réel (date + confirmation) | les vrais prospects, après les vérifications |

## Ce que fait le moteur, email par email

1. Une campagne est « en cours », la pause depuis le dernier envoi est écoulée, on est dans la plage horaire et le quota du jour n'est pas atteint.
2. Il choisit l'action suivante, dans cet ordre : un nouvel essai après une erreur temporaire, puis une relance due (le délai est passé, sans réponse ni STOP ni désinscription), puis un premier email.
3. **Juste avant l'envoi**, il revérifie la liste de suppression, le statut du prospect et celui de la campagne.
4. Il **réserve l'envoi en base** avant de contacter le serveur SMTP. Un index unique interdit un deuxième envoi réel de la même étape au même prospect.
5. Il envoie un message à un seul destinataire, sans Cc ni Bcc, puis enregistre le résultat, écrit `sent_log.csv` et tire la pause suivante (entre 120 et 240 s).

**Erreurs SMTP**

| Cas | Effet |
|---|---|
| 4xx ou coupure réseau | nouvel essai 15 min plus tard, puis 30 min (3 essais au maximum) |
| 5xx sur l'adresse (5.1.1…) | adresse marquée en erreur et ajoutée à la liste de suppression |
| 5.7.x ou 554 (refus pour spam ou réputation) | **toutes les campagnes s'arrêtent** (problème de délivrabilité) |
| Identifiants refusés | **toutes les campagnes s'arrêtent** |

**Coupe-circuit** : la campagne s'arrête après 3 erreurs d'affilée, au-delà de 20 % d'erreurs sur les 20 derniers envois, ou au-delà de 10 % d'adresses invalides. Les seuils se règlent dans `.env`.

**Après un crash** : un envoi resté « en cours » passe en **incertain**. Il n'est jamais renvoyé automatiquement, parce qu'on ne sait pas si le serveur l'a accepté : mieux vaut un email manquant qu'un doublon.

**Autres doublons évités** : un même email sur deux fiches est refusé à l'import. Une personne n'est pas recontactée par une autre campagne pendant 90 jours (`DELAI_ENTRE_CAMPAGNES_JOURS`).

## Réponses, STOP et rebonds (IMAP, recommandé)

Avec `IMAP_*` renseigné, la boîte est relevée toutes les 10 minutes pendant les envois, ou à la demande (page Configuration) :
- une réponse fait passer le prospect en « a répondu » : il n'est plus relancé ;
- STOP, « désinscrire », « ne plus me contacter »… ajoutent l'adresse à la liste de suppression. Seul le texte nouveau est lu : la citation de notre propre email, qui contient « STOP », est ignorée ;
- un message d'absence automatique est ignoré : la relance partira quand même ;
- un rebond définitif marque l'adresse en erreur.

Sans IMAP, utilisez le bouton **A répondu** dans la page Prospects.

## Prospection automatique (métier + zone + nombre)

Pages **Prospection auto → Validation → Suivi** de l'interface, ou en ligne de commande :

```bash
python3 prospecter.py --dry-run       --metier plombier --zone Grenoble --nombre 10   # simulation : rien d'enregistré, IA factice, 0 $
python3 prospecter.py --auto-prospect --metier "plombier, chauffagiste" --zone 38 --nombre 30
python3 prospecter.py --auto-campaign --metier électricien --zone "Isère" --nombre 40  # + campagne « emails IA » en brouillon
python3 prospecter.py --review                                                        # relire / valider / rejeter un par un
```
Options : `--type tous|avec_site|sans_site`, `--source osm|apify`, `--offre "…"`, `--json`.
Zone : ville, code postal (`38500`), département (`38`, `Isère`), région (`région Auvergne-Rhône-Alpes`).

**Aucun envoi n'a lieu pendant la prospection.** Ensuite : valider les emails (page *Validation*), ouvrir la campagne
« emails IA », vérifier (aperçu, simulation, test vers `EMAIL_TEST`), puis programmer avec la confirmation par le nom — comme avant.

### Les 12 étapes
1. Recherche : **OpenStreetMap** (Overpass, gratuit, © contributeurs OSM, licence ODbL) ou **Google Maps via Apify** (payant, plafond `APIFY_BUDGET_USD`).
   La zone est résolue par geo.api.gouv.fr. OSM est gratuit mais incomplet (ex. 31 plombiers en Isère, dont 13 avec site) : Apify trouve beaucoup plus.
2. Dédoublonnage : identifiant de la source, site, téléphone, email, nom + ville — contre toute la base (recherches et imports précédents).
3–4. Visite du site : `robots.txt` respecté, 1 requête/s/site, 6 pages max (accueil, contact, mentions légales, à propos, prestations),
   HTML seulement, adresses privées refusées. Seuls des **faits mesurés** sont gardés (https, balise viewport, année du copyright, CMS déclaré,
   formulaire, téléphone cliquable, réseaux sociaux, extraits de texte), en cache 30 jours — pas le HTML.
5–6. Emails : uniquement ceux **écrits en clair** (lien `mailto:` ou texte) sur le site, ou publiés dans OSM. Rien n'est deviné,
   rien n'est décodé (une adresse masquée reste masquée). Score de fiabilité 0–100 (même domaine que le site, adresse générique,
   page contact/mentions, MX valide ; malus pour un domaine tiers ou une adresse nominative ; webmail accepté). Source et score enregistrés.
   En dessous de `EMAIL_CONFIANCE_MIN`, ou si l'adresse est dans la liste de suppression : entreprise suivante.
7–9. IA : **un seul appel par entreprise** (analyse + angle + email 1 + relance), sortie JSON structurée, mis en cache
   (faits + offre + version du prompt + modèle) : jamais deux analyses payées pour le même site. Chaque observation doit citer une
   preuve copiée des faits ; les contrôles automatiques signalent preuve introuvable, angle non justifié, expressions interdites
   (« je me permets », « suite à notre échange », « Re : »…), longueur, nom absent, début déjà utilisé, relance trop proche.
10–12. Enregistrement, campagne « emails IA » en brouillon, et validation humaine obligatoire (`AUTO_VALIDATION=0`).

### Coûts IA
Défaut : `claude-haiku-5-5` (0,10 $ / 0,50 $ par million de jetons) ≈ **0,0007 $ par entreprise**, soit ~7 centimes pour 100.
`IA_BUDGET_USD` plafonne chaque recherche. Changer de modèle : `IA_MODELE`. Gratuit en local : installer Ollama, puis
`IA_FOURNISSEUR=ollama` et `IA_MODELE=qwen2.5:7b` (qualité moindre : relisez d'autant plus).
Installer le SDK Anthropic (seule dépendance, facultative) : `python3 -m pip install --user anthropic`, puis
`ant auth login` ou `ANTHROPIC_API_KEY=` dans `.env`.

### Suivi
Colonnes : entreprise, secteur, ville, site, email, source, fiabilité, analyse, opportunité, email généré, statut d'envoi,
premier contact, réponse, relance. Statuts calculés : Entreprise trouvée, Email trouvé, Analyse terminée, Email généré (validé),
En attente de validation, Envoyé, Répondu, À relancer, Désinscrit, Adresse invalide.

### Règles respectées
Sources publiques et autorisées ; `robots.txt` ; aucun contournement (captcha, connexion, anti-robot, adresses masquées) ;
pas de collecte massive : seules les coordonnées professionnelles publiées par l'entreprise sont gardées, et l'IA ne reçoit
ni téléphone ni email. La liste de suppression (opposition) est vérifiée avant l'analyse et juste avant chaque envoi.
Apify / Google Maps : les conditions de Google interdisent l'extraction automatisée de Maps ; c'est Apify qui l'opère,
à vos risques — préférez OSM si vous voulez rester strictement dans les clous.

## Configuration email et délivrabilité

### Domaine secondaire

Ne prospectez **jamais** depuis le domaine du site principal. Un problème de réputation toucherait alors aussi vos emails clients et vos alertes du matin. Achetez un domaine proche, par exemple `alertes-chantiers-isere.fr` si le site est `alertes-chantiers.fr`. Créez-y une vraie boîte, faites rediriger ce domaine vers le site principal, et renseignez `DOMAINE_PRINCIPAL` pour que l'application vérifie la séparation.

### DNS du domaine secondaire

Votre service d'envoi donne les valeurs exactes. Exemple avec Resend :

| Type | Nom | Valeur | Rôle |
|---|---|---|---|
| TXT | `resend._domainkey` | `p=MIGf…` (clé fournie) | **DKIM** : signature des emails |
| MX | `send` | `feedback-smtp.eu-west-1.amazonses.com` (priorité 10) | rebonds |
| TXT | `send` | `v=spf1 include:amazonses.com ~all` | **SPF** de l'adresse de retour → mettre `SPF_DOMAINE=send.votre-domaine` |
| TXT | `_dmarc` | `v=DMARC1; p=none; rua=mailto:dmarc@votre-domaine` | **DMARC** : commencez en `p=none`, puis passez à `quarantine` |

Un seul enregistrement SPF par nom. La page **Configuration** vérifie SPF, DKIM et DMARC avec `dig`, et bloque l'envoi réel s'il en manque un.

### SMTP chez Resend

Serveur `smtp.resend.com`, port 587 (`starttls`) ou 465 (`ssl`). L'utilisateur est `resend` et le mot de passe est une clé API limitée à l'envoi. L'offre gratuite permet 100 emails par jour : gardez `QUOTA_JOUR` en dessous. Les alertes du matin du SaaS passent par le même compte, sauf si vous en créez un séparé (recommandé).

### Bonnes pratiques appliquées

- Version HTML et version texte identiques.
- Pas de pixel de suivi ni de lien raccourci.
- En-têtes `List-Unsubscribe` et `List-Unsubscribe-Post` (désinscription en un clic, RFC 8058).
- Relance dans le même fil (`In-Reply-To`).
- Rythme lent, envoi en jours ouvrés.

Démarrez petit, avec 10 à 20 emails par jour la première semaine, puis augmentez progressivement. Le système ne contourne aucune protection des fournisseurs.

### Identifiants

Ils se trouvent uniquement dans `emailing/.env` (`chmod 600`), qui est ignoré par git. L'interface n'affiche jamais les mots de passe. Si une clé fuit, révoquez-la chez le fournisseur.

## Désinscription publique (obligatoire avant un envoi réel)

L'application ouvre deux ports locaux :
- `127.0.0.1:8765` : l'**interface**. Elle ne doit **jamais** être exposée sur Internet.
- `127.0.0.1:8766` : uniquement la page `/desinscription`. C'est **le seul port à publier en HTTPS**.

Le plus simple avec votre stack Cloudflare est un **Cloudflare Tunnel** : `cloudflared tunnel --url http://127.0.0.1:8766`, rattaché à un nom stable comme `desinscription.votre-domaine-prospection.fr`. Indiquez ensuite cette adresse dans `URL_DESINSCRIPTION=https://…`. Tant que l'URL n'est pas publique en HTTPS, l'envoi réel est bloqué. Je n'ai rien déployé.

Les liens sont signés (HMAC avec `SECRET_DESINSCRIPTION`) : impossible de désinscrire quelqu'un d'autre. Ouvrir la page affiche un bouton de confirmation, pour que les robots antivirus qui suivent les liens ne désinscrivent pas à tort. Le bouton « Se désabonner » de Gmail, lui, agit en un clic.


**Option toujours en ligne (recommandée)** : `desinscription-worker/`, une page Cloudflare gratuite qui répond même
Mac éteint ; l'application synchronise la liste toutes les 5 min et n'envoie rien si elle n'est pas à jour
(`DESINSCRIPTION_MODE=worker`). Étapes dans `desinscription-worker/README.md`.

## Conformité (B2B France, RGPD) : à faire valider par un juriste

- **Prospection B2B par email** : elle est permise sans consentement préalable si le message concerne l'activité professionnelle du destinataire (règle de la CNIL). Le ciblage par métier sert à garantir cette pertinence.
- **Information (article 14 du RGPD)** : chaque email indique l'expéditeur (raison sociale, SIREN, adresse, contact), l'origine des coordonnées (« Google Maps ») et un moyen d'exercer ses droits. Mettez une politique de confidentialité en ligne (`LIEN_CONFIDENTIALITE`) avec la finalité, la base légale (intérêt légitime), la durée de conservation (la CNIL recommande 3 ans après le dernier contact) et les droits.
- **Droit d'opposition** : un lien dans chaque email, la réponse « STOP » et l'ajout manuel. La liste de suppression n'est jamais vidée et elle est vérifiée avant chaque envoi.
- Une personne qui a répondu n'est plus relancée. Il y a 2 emails au maximum par séquence.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Les 59 tests (36 d'origine + 23 pour la prospection, dans `tests/test_prospection.py`) couvrent :
1. le dry-run ;
2. le mode test (dont un envoi réel vers un faux serveur SMTP local) ;
3. la personnalisation ;
4. les liens de désinscription (jeton, page publique, un clic) ;
5. les doublons ;
6. la reprise après un crash ;
7. les erreurs SMTP (classement, nouvel essai, arrêts) ;
8. l'intervalle, le quota et la plage horaire ;
9. les exclusions (réponse, STOP, absence automatique, rebond, vérification de dernière seconde) ;
10. la sécurité de l'interface (jeton, en-tête Host) ;
11. la prospection, sur de faux sites servis en local avec une IA factice (aucun réseau, aucun coût) : faits relevés, robots.txt,
    adresse masquée non décodée, fiabilité, cache, doublons entre recherches, opposition, dry-run sans écriture, contrôles
    anti-invention, cache IA, campagne « emails IA » (seuls les validés partent, message dévalidé exclu), suivi, API.

## Architecture

```
app.py                    lancement (moteur + serveurs)
moteur/config.py          configuration (.env)
moteur/controles.py       vérifications avant envoi (SMTP, DNS, mentions, liens)
moteur/dns.py             SPF / DKIM / DMARC / MX via dig
moteur/prospects.py       import CSV, édition, éligibilité
moteur/personnalisation.py variables, HTML responsive + texte brut, mentions
moteur/composition.py     message MIME, en-têtes ; pièces jointes prévues (PieceJointe)
moteur/envoi.py           SMTP réel / simulation, classement des erreurs
moteur/planificateur.py   moteur : rythme, quota, nouveaux essais, coupe-circuit, reprise, test
moteur/campagne.py        campagnes : création, ciblage, simulation, test, programmation
moteur/desinscription.py  liens signés, liste de suppression
moteur/boite.py           IMAP : réponses, STOP, rebonds
moteur/journal.py         sent_log.csv
moteur/stockage.py        SQLite (donnees/emailing.sqlite3)
prospecter.py             prospection en ligne de commande (--auto-prospect, --auto-campaign, --review, --dry-run)
moteur/sources.py         zone (geo.api.gouv.fr), OpenStreetMap (Overpass), Apify
moteur/web.py             robot poli : robots.txt, 1 req/s/site, cache, garde anti-adresses privées
moteur/collecte.py        faits objectifs du site, emails publiés + fiabilité
moteur/ia.py              fournisseurs IA (anthropic, ollama, factice), prompt, cache, contrôles anti-invention
moteur/redaction.py       emails générés : validation, modification, branchement sur les campagnes
moteur/pipeline.py        les 12 étapes, progression, annulation, dry-run
moteur/suivi.py           tableau de suivi et statuts
web/serveur.py            API de l'interface + page publique de désinscription
web/static/               interface (HTML, CSS, JS sans framework)
```

**Pièces jointes PDF (plus tard)** : `composition.construire()` accepte déjà `pieces_jointes=[PieceJointe(nom, contenu, "application/pdf")]`. Il restera à stocker les fichiers par campagne, à ajouter un champ dans l'interface et à les transmettre dans `Moteur.message()`. Attention : une pièce jointe dans un premier email froid dégrade la délivrabilité. Mieux vaut la réserver à la relance, ou mettre un lien.

## Accès depuis Internet (interface protégée par mot de passe)

Par défaut, l'interface n'est joignable que depuis ce Mac. Pour l'ouvrir ailleurs (téléphone, autre ordinateur) :

1. Dans `.env` : `ADMIN_MOT_DE_PASSE=` (16 caractères minimum) et `ADMIN_HOTES_PUBLICS=.trycloudflare.com`.
2. Lancez l'application (`python3 app.py`), puis le tunnel : `cloudflared tunnel --url http://127.0.0.1:8765`.
3. Ouvrez l'adresse `https://….trycloudflare.com` affichée et connectez-vous.

Protection : sans mot de passe solide, tout hôte public est refusé ; session de 12 h (cookie HttpOnly, Secure,
SameSite=Strict) ; 10 essais ratés = blocage 15 min ; chaque connexion apparaît dans le journal des événements.
Limites : l'adresse trycloudflare change à chaque lancement du tunnel et le Mac doit rester allumé. Avec un domaine
sur Cloudflare, préférez un tunnel nommé (`admin.votre-domaine.fr`) protégé par Cloudflare Access.
