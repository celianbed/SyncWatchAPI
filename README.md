# SyncWatch API

API du projet SyncWatch (suivi de séries et de films : recherche via TMDB,
suivi, marquage des épisodes vus, prochain épisode à regarder, avis,
statistiques et notifications de diffusion).

L'application mobile (Flutter) qui consomme cette API vit dans un dépôt
séparé, `SyncWatchApp`.

- `api/` — les routes FastAPI
- `core/`, `db/`, `models/`, `schemas/`, `services/` — configuration, accès
  base de données, modèles SQLAlchemy, schémas Pydantic, logique métier

## Stack

FastAPI · SQLAlchemy 2 · PostgreSQL (Neon en prod) · Alembic ·
JWT (PyJWT) · bcrypt · httpx (client TMDB) — déployé sur Render.

## Lancer en local

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
# créer .env : DATABASE_URL, SECRET_KEY, TMDB_API_TOKEN
.venv/bin/alembic upgrade head
.venv/bin/uvicorn main:app --reload
```

Documentation interactive : http://127.0.0.1:8000/docs

## Connexion externe et notifications

Connexion Google (`POST /auth/google`) et Apple (`POST /auth/apple`) : le jeton
d'identité fourni par l'app est vérifié côté API, puis lié au compte de la même
adresse mail s'il existe. Apple n'envoie l'adresse qu'à la toute première
autorisation : c'est le claim `sub`, stocké dans `utilisateur.sub_apple`, qui
identifie le compte aux connexions suivantes.

Variables associées :

| Variable | Rôle |
| --- | --- |
| `GOOGLE_CLIENT_ID` | client OAuth « Web » (audience du `id_token` Google) |
| `APPLE_BUNDLE_ID` | identifiant du bundle iOS (audience du jeton Apple) |
| `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY` | clé Sign in with Apple, pour révoquer l'accès quand un compte est supprimé |
| `FIREBASE_CREDENTIALS_JSON` | compte de service Firebase (push FCM → Android et APNs) |

Vides, ces variables ne cassent rien : la connexion concernée répond 503 et les
push sont seulement journalisés.

`DELETE /utilisateurs/moi` supprime définitivement le compte et tout ce qui s'y
rattache (exigence App Store 5.1.1 v) ; l'accès Apple est révoqué au passage.

## Tests

Les tests tournent sur une base Postgres dédiée (`sync_watch_test`, créée
automatiquement), chaque test dans une transaction annulée. Les appels TMDB
sont doublés — aucun accès réseau.

```bash
.venv/bin/python -m pytest tests
```

Postgres en conteneur (outil `container` d'Apple, macOS 26+), si tu n'en as pas
en local — le mot de passe doit être celui de `DATABASE_URL` dans `.env` :

```bash
container system start
container run -d --name syncwatch-postgres \
    -e POSTGRES_PASSWORD=<mot de passe du .env> -p 5432:5432 postgres:17
```

La base `sync_watch_test` est créée toute seule au premier test. La base de
développement `sync_watch`, elle, ne l'est pas : voir la synchronisation depuis
la prod plus bas.

## Synchroniser la base locale depuis la prod

```bash
# créer .env.prod (jamais committé) : DATABASE_URL=<url Neon>
./scripts/sync-db-depuis-prod.sh
```

Écrase le contenu de la base locale avec un dump de la base de prod (Neon).
À lancer à la demande — jamais automatique.

## Déploiement

Le service tourne sur Render. `render.yaml` sert de référence pour la
commande de démarrage et les variables attendues ; **les valeurs font foi
dans le tableau de bord Render**, à renseigner là.

La région (Francfort, comme la base) se choisit à la création du service et ne
se change plus. Déménager veut dire recréer un service avec les mêmes variables
(`SECRET_KEY` identique, sinon tout le monde est déconnecté), y déplacer les
domaines, puis remplacer le secret GitHub `RENDER_DEPLOY_HOOK`.

Variables : `DATABASE_URL` (Neon, avec `?sslmode=require`), `TMDB_API_TOKEN`,
`SECRET_KEY`, `CRON_SECRET`, `FIREBASE_CREDENTIALS_JSON`.

### Liens partagés (`syncwatch.fr`)

`api/partage.py` sert les pages derrière les liens de l'app :

| Lien | Page |
|---|---|
| `/u/{pseudo}` | un profil, si la personne a activé « Visible sans l'app » |
| `/u/{pseudo}?i=1` | une invitation : marche toujours, ne montre rien de plus |
| `/s/{ref}` et `/f/{ref}` | une série, un film (référence TMDB, lus dans le cache) |
| `/c/{id}-{signature}` | une collection publique (lien fourni par l'API) |

- Ces formes sont figées : l'app publiée et des liens déjà envoyés en dépendent.
- `/.well-known/apple-app-site-association` dit à iOS d'ouvrir ces liens dans
  l'app. Apple le lit sans suivre de redirection : `syncwatch.fr` doit répondre
  directement. Un changement n'est pas immédiat : les serveurs d'Apple relisent
  le fichier sous 24 h environ, un iPhone à peu près une fois par semaine.
- `/.well-known/assetlinks.json` fait la même chose pour Android. Il lui faut
  l'empreinte de la clé qui signe l'app (`EMPREINTES_ANDROID`) : celle de Google
  Play, à copier depuis la Play Console, et celle de la clé d'envoi pour les APK
  installés à la main. Android vérifie à l'installation de l'app.
- Un profil n'a de page que si la personne l'a ouverte (`profil_partage`, éteint par
  défaut). Elle montre ce qui est déjà public dans l'app, jamais le texte des avis ni
  le temps passé.
- L'aperçu d'un profil dans une conversation est une image fabriquée par l'API
  (`/u/{pseudo}/apercu.jpg`, voir `services/image_profil.py`). Elle a besoin des
  polices de `assets/polices/`.
- `URL_PLAY_STORE` fait apparaître le bouton Google Play sur ces pages.
- La variable `URL_PUBLIQUE` porte l'adresse du site (`https://syncwatch.fr`).
  L'ancien nom, `URL_BASE_API`, reste accepté.
- La signature des collections vient de `SECRET_KEY` : changer cette clé casse
  les liens de collection déjà envoyés.
- `syncwatch.fr` tout court présente l'app. Dans un navigateur, une adresse qui
  n'a pas de page (`api.syncwatch.fr`, une route de l'API) affiche « Il n'y a
  rien ici ». L'app ne demande pas de HTML : elle garde ses réponses JSON. Pour
  les lire à la main, passer par `curl` ou, en local, par `/docs`.

### Tâches cron externes

Elles ne sont pas gérées par Render : **sans elles, aucune notification de
diffusion ne part**. Deux tâches, sur cron-job.org ou équivalent.

| Tâche | Appel | Fréquence |
|---|---|---|
| Maintien en éveil | `GET /health` | toutes les 10 min |
| Scan des diffusions | `POST /taches/scan-diffusions`, en-tête `X-Cron-Secret` | toutes les 2 h |

Le maintien en éveil n'est pas un confort : le plan gratuit endort le service
après 15 min d'inactivité et le réveil prend près d'une minute (mesuré à
56,7 s), au-delà du délai maximal de cron-job.org — la tâche de scan
échouerait donc systématiquement. Coût : environ 730 h/mois sur les 750 h
offertes, donc plus de place pour un second service gratuit.

`/health` ne touche **pas** la base, exprès : Render l'appelle aussi toutes
les quelques secondes (contrôle de santé). Avec un `SELECT 1`, Neon ne se
mettait jamais en veille et consommait son quota de calcul gratuit
(100 CU-h/mois) en continu. Neon dort donc quand personne n'utilise l'app ;
la première requête après une pause attend son réveil (de l'ordre de la
seconde). Pour vérifier la base à la main : `GET /health/base` (ni contrôle
de santé ni cron dessus, chaque appel réveille Neon).

Le scan répond tout de suite `202 {"statut": "lance"}` et tourne ensuite en
arrière-plan, dans un thread à part : il peut durer plus que les 30 s de
cron-job.org, et ne doit pas geler l'API. Il ne relit que les saisons encore
vivantes (épisode récent ou sans date, nombre d'épisodes changé, saison
nouvelle) : 7 sur 119 en décembre 2026, contre 4 min 30 quand il relisait tout.
L'API (Render) et la base (Neon) sont toutes les deux à Francfort depuis le
23 décembre 2026. Avant, l'API était en Oregon et chaque requête SQL coûtait
environ 140 ms ; l'aller-retour n'est plus mesurable depuis l'extérieur.
Son bilan (« Scan des diffusions : N série(s)… ») se lit dans les journaux
Render ; une erreur part dans Sentry. Il est idempotent, et un appel reçu
pendant qu'un scan tourne est ignoré.

Quand un épisode est notifié (`scanner_diffusions`) :
- **le lendemain de sa date TMDB**, car TMDB donne la date de diffusion locale,
  souvent américaine : un épisode diffusé le 15 à 23 h à New York sort le 16 à
  5 h à Paris ;
- **entre 9 h et 22 h, heure de Paris** : pas de push la nuit ;
- **avec un jour de rattrapage** : si tous les passages du lendemain échouent,
  le surlendemain s'en charge.

Chaque notification est enregistrée avant son push : une panne FCM est
signalée dans Sentry, sans renvoyer le push au passage suivant ni priver les
autres abonnés.

La valeur de `X-Cron-Secret` est celle de `CRON_SECRET` **dans le tableau de
bord Render** — elle y est générée, et n'est écrite nulle part dans le dépôt.

### Pourquoi pas de planificateur interne

L'API n'en a plus (APScheduler retiré en décembre 2026). Il vivait dans le
processus, donc un redéploiement à l'heure du job faisait perdre le passage, et
son job ne resynchronisait pas le cache TMDB : il ne créait aucune
notification, sans lever d'erreur. Le cron externe est le seul déclencheur.
