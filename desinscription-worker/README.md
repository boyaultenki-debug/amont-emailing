# Page de désinscription toujours en ligne (Cloudflare Worker)

Gratuit (offre Workers Free + KV). Rien n'est déployé tant que vous ne lancez pas `npx wrangler deploy`.

## Pourquoi
La page servie par l'application (port 8766) ne répond que si votre Mac est allumé. Celle-ci répond tout le temps.
Elle garde la liste des adresses désinscrites ; l'application la recopie dans sa liste de suppression toutes les
5 minutes et avant chaque envoi. **Si la dernière synchronisation réussie date de plus de 30 minutes, l'application
n'envoie plus rien** jusqu'au retour de la connexion.

## Déployer (une fois)
```bash
cd "SAAS Alertes Chantiers/emailing/desinscription-worker"
npx wrangler login                                   # compte Cloudflare (gratuit)
npx wrangler kv namespace create DESINSCRITS         # copiez l'id affiché dans wrangler.jsonc
npx wrangler secret put SECRET_DESINSCRIPTION        # collez la valeur SECRET_DESINSCRIPTION de emailing/.env
npx wrangler secret put JETON_SYNCHRO                # collez la valeur DESINSCRIPTION_JETON_SYNCHRO de emailing/.env
npx wrangler deploy                                  # affiche l'adresse https://desinscription.<compte>.workers.dev
```
Puis dans `emailing/.env` :
```
URL_DESINSCRIPTION=https://desinscription.<compte>.workers.dev
DESINSCRIPTION_MODE=worker
```
Vérifiez : page Configuration de l'interface (« Synchronisation des désinscriptions » doit être verte).

Quand votre domaine sera sur Cloudflare, décommentez `routes` dans `wrangler.jsonc` pour utiliser
`https://desinscription.votre-domaine.fr` (plus crédible qu'un workers.dev), redéployez et mettez à jour `URL_DESINSCRIPTION`.

**Ne changez plus jamais `SECRET_DESINSCRIPTION`** une fois des emails envoyés : les liens déjà partis deviendraient invalides.

## Ce qu'il fait
- `GET /desinscription?t=…` : page de confirmation avec un bouton (un simple clic sur le lien ne désinscrit pas :
  les antivirus de messagerie ouvrent les liens tout seuls).
- `POST /desinscription?t=…` : désinscription (bouton, ou « Se désabonner » de Gmail / Yahoo, RFC 8058).
- `GET /api/desinscrits` : liste, protégée par `JETON_SYNCHRO`, lue par l'application.
- Ne stocke que les adresses désinscrites, la date et l'origine du clic.
