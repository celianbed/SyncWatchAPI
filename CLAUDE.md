# SyncWatch API — consignes pour Claude

API FastAPI de SyncWatch (suivi de séries et de films). L'app Flutter vit dans
`../SyncWatchApp`. Le README détaille l'installation ; ce fichier dit comment
travailler dans le dépôt sans casser la prod.

## Langue et conventions

- Répondre en français. Code, noms, commentaires et messages d'erreur sont en
  français : garder ce style.
- Commits en Conventional Commits, en français : `fix(scan): …`,
  `feat(avis): …`, `build(deps): …`. Le corps explique le pourquoi.
- Ne committer ou pousser que sur demande. Travailler sur une branche
  (`fix/…`, `feat/…`), puis fast-forward sur `main`.

## Commandes

- Python : toujours `.venv/bin/python` (3.12). Le `python3` du système est en
  3.9 et ne lit pas le code (`match`…).
- Tests : `.venv/bin/python -m pytest -q`. Environ 350 tests, ~4 min.
  - Il faut un Postgres local sur `localhost:5432` (URL de `.env`), sinon tout
    échoue en `OperationalError`. Le démarrer avec l'outil `container`
    d'Apple (commandes dans le README, section Tests).
  - La base `sync_watch_test` est créée toute seule. Chaque test tourne dans
    une transaction annulée.
  - TMDB est doublé par `tests/faux_tmdb.py` : aucun test ne touche le réseau.
- Lancer en local : `.venv/bin/uvicorn main:app --reload`.
- Migrations : `.venv/bin/alembic revision --autogenerate -m "…"`, puis relire
  le fichier généré.

## Déploiement

- Un push sur `main` déploie sur Render.
- La commande de démarrage lance `alembic upgrade head` : **une migration
  poussée s'exécute aussitôt sur la base de prod**. Elle doit être sûre sur
  des données existantes.
- Les valeurs des variables d'environnement font foi dans le tableau de bord
  Render. `render.yaml` ne sert que de référence.

## Prod et secrets — règles strictes

- `.env.prod` contient l'URL Neon du propriétaire de la base (tous les droits).
  - Ne jamais afficher ses valeurs, ne jamais le committer.
  - Le lire avec `dotenv_values(".env.prod")`. `source` échoue à cause du `&`
    dans l'URL.
- Les requêtes sur la prod sont en lecture seule, ouvertes par
  `SET TRANSACTION READ ONLY`. Une écriture en prod demande une demande
  explicite de l'utilisateur.
- `scripts/sync-db-depuis-prod.sh` **écrase** la base locale. Ne jamais le
  pointer vers une base distante : une restauration mal dirigée a déjà détruit
  la prod une fois.
- `CRON_SECRET` n'existe que dans Render. Ne jamais demander à le voir.

## Architecture

- `api/` : routes fines. `services/` : logique métier. `models/` (SQLAlchemy 2),
  `schemas/` (Pydantic v2), `core/` (configuration, JWT, quotas slowapi,
  Sentry), `templates/` (pages HTML servies).
- Les sessions SQLAlchemy sont **synchrones**. Une route n'est `async` que si
  elle attend TMDB (httpx).
- TMDB passe par `services/tmdb_client.py`. Les fiches sont mises en cache dans
  les tables `serie`, `saison`, `episode`, `film`, et rafraîchies par
  `services/catalogue_service.py`.
- Les horodatages sont avec fuseau (`DateTime(timezone=True)`).

## Tâches planifiées

Elles sont déclenchées par cron-job.org, pas par l'API (voir le README) :
- `GET /health` toutes les 10 min, pour garder Render éveillé. La route ne
  touche **pas** la base, exprès : Render l'appelle aussi toutes les quelques
  secondes, et Neon ne dormirait jamais (quota de calcul gratuit). Ne pas y
  remettre de SQL ; la base se vérifie à la main avec `GET /health/base` ;
- `POST /taches/scan-diffusions` toutes les 2 h, avec l'en-tête
  `X-Cron-Secret` : resynchronisation TMDB, puis notifications de diffusion.
  Il répond 202 aussitôt et tourne dans un thread (plusieurs minutes) : son
  bilan est dans les journaux Render, pas dans la réponse.

Pas de planificateur dans l'API (APScheduler retiré) : le cron externe est le
seul déclencheur. Un épisode est notifié le lendemain de sa date TMDB, entre
9 h et 22 h à Paris, avec un jour de rattrapage (`scanner_diffusions`).

## Pièges connus

- **Les données TMDB ne sont pas stables.** Un id d'épisode ou de saison peut
  changer, et des numéros peuvent être échangés (cas Chicago Med S12E5/E6,
  décembre 2026). Les upserts doivent le tolérer, et une série en échec ne doit
  jamais bloquer les autres. Voir `_liberer_numeros` dans `catalogue_service`.
- **Pas d'échec silencieux.** Une erreur dans une tâche de fond doit partir
  dans Sentry (`journal.exception`), pas disparaître.
- Les clés YouTube et les autres données TMDB sont injectées dans l'app : les
  traiter comme non fiables.
- **Compter les allers-retours SQL** (boucles, N+1, relations paresseuses), pas
  seulement les lignes. L'API et Neon sont tous les deux à Francfort depuis le
  23 décembre 2026 : une requête ne coûte presque plus rien, mais elle coûtait
  140 ms quand l'API était en Oregon. Les « ~140 ms » des commentaires datent
  de là.
- **Une route `async def` qui touche la session SQL gèle toute l'API** le temps
  de ses requêtes. Un travail long (plus de quelques secondes) ne se fait pas
  dans la requête : voir `api/taches.py`, où le scan tourne dans un thread.
  Dans une route async, le SQL passe par `core.concurrence.en_thread` (ou une
  dépendance synchrone), réponse comprise : FastAPI sérialise sur la boucle,
  et un attribut ORM expiré ou une relation paresseuse y relancerait du SQL.
  `tests/sonde_boucle.py` vérifie qu'aucune requête ne part de la boucle.

## Façon de travailler

- Chaque bug corrigé reçoit un test de non-régression. Vérifier que ce test
  **échoue sur l'ancien code** avant de conclure.
- Sécurité : utiliser la skill `audit-secu`. Constater d'abord, puis ne
  modifier le code qu'après validation de l'utilisateur.
- Logique et architecture : utiliser la skill `audit-archi` (après un
  incident, avant une fonctionnalité ou une mise en prod). Après la correction
  d'un bug, chercher les problèmes du même genre ailleurs, pas seulement le cas
  signalé.

## Agents du projet (`.claude/agents/`)

- `relecteur-fastapi` : relecture d'une branche ou d'une route avant de pousser.
- `chasseur-echecs-silencieux` : erreurs avalées, tâches de fond qui
  échouent sans alerte.
- `chasseur-lenteurs` : boucle gelée par une route async, requêtes SQL en
  boucle, appels TMDB en série ou en double, tâches trop longues pour leur
  cron.
