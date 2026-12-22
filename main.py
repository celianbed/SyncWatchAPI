# main.py
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as ErreurHTTP

from api import (accueil, activite, auth, avis, calendrier, collection, decouverte,
                 films, legal, moderation, notifications, partage, recherche, series, stats,
                 taches, utilisateurs, visionnage)
from core.config import SECRET_KEY_PAR_DEFAUT, settings
from core.limitation import brancher_limitation
from core.validation import gestionnaire_erreurs_validation

# Sans configuration, Python n'affiche que WARNING et au-delà : le bilan du scan
# (INFO) n'apparaîtrait jamais dans les journaux Render. INFO pour ce seul
# module : httpx journalise chaque requête TMDB en INFO.
logging.basicConfig(level=logging.WARNING,
                    format="%(levelname)s:     %(name)s - %(message)s")
logging.getLogger("api.taches").setLevel(logging.INFO)

# Suivi d'erreurs : à initialiser AVANT la création de l'app (sinon inactif).
# Collecte réduite au strict nécessaire : cf. core/suivi_erreurs.py.
if settings.SENTRY_DSN:
    from core.suivi_erreurs import initialiser_sentry
    initialiser_sentry(settings.SENTRY_DSN, settings.SENTRY_ENV)
from db.database import get_db
from services.cache import Cache
from services.tmdb_client import ClientTMDB


@asynccontextmanager
async def lifespan(app: FastAPI):

    # Refus de démarrer avec la clé de signature par défaut : elle est publique
    # (dans le dépôt), donc n'importe qui pourrait forger un jeton d'accès.
    if settings.SECRET_KEY == SECRET_KEY_PAR_DEFAUT:
        raise RuntimeError(
            "SECRET_KEY non configurée : définissez-la dans .env (local) ou dans "
            "les variables d'environnement (production).")

    # un seul client TMDB pour toute la vie de l'app (réutilise les connexions)
    app.state.tmdb = ClientTMDB()

    # cache partagé : REDIS_URL vide = désactivé, l'app recalcule à chaque appel
    app.state.cache = Cache(settings.REDIS_URL)

    yield

    await app.state.tmdb.fermer()
    await app.state.cache.fermer()


app = FastAPI(
    title="SyncWatch API",
    description="Suivi de séries et de films : historique de visionnage, avis, notifications de sortie.",
    version="0.1.0",
    lifespan=lifespan,
    # En prod (DOCS_ACTIVES=false) : pas de /docs, /redoc ni /openapi.json exposés.
    docs_url="/docs" if settings.DOCS_ACTIVES else None,
    redoc_url="/redoc" if settings.DOCS_ACTIVES else None,
    openapi_url="/openapi.json" if settings.DOCS_ACTIVES else None,
)

# Origines ouvertes : acceptable car l'API n'a pas de front web et n'utilise ni
# cookie ni session navigateur (jeton Bearer). Ne JAMAIS ajouter
# allow_credentials=True sans restreindre allow_origins à une liste explicite.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Limitation de débit : renvoie 429 au-delà des quotas (cf. core/limitation.py)
brancher_limitation(app)


@app.exception_handler(ErreurHTTP)
async def erreur_http(request: Request, erreur: ErreurHTTP):
    if partage.dans_un_navigateur(request):
        return partage.page_vide(erreur.status_code)
    return await http_exception_handler(request, erreur)


@app.exception_handler(RequestValidationError)
async def erreur_validation(request: Request, erreur: RequestValidationError):
    """422 : une phrase française dans `detail`, pas la liste technique par défaut."""
    if partage.dans_un_navigateur(request):
        return partage.page_vide(422)
    return await gestionnaire_erreurs_validation(request, erreur)


@app.api_route("/", methods=["GET", "HEAD"], tags=["sante"])
def racine(request: Request):
    if partage.dans_un_navigateur(request):
        return partage.page_accueil(request)
    reponse = {"application": "SyncWatch"}
    if settings.DOCS_ACTIVES:
        reponse["documentation"] = "/docs"
    return reponse


@app.get("/health", tags=["sante"])
async def health():
    """L'API répond. Ne touche pas la base, et c'est voulu.

    Render l'appelle toutes les quelques secondes (contrôle de santé) et
    cron-job.org toutes les 10 min (maintien en éveil). Avec un `SELECT 1`,
    Neon ne se mettait jamais en veille et consommait son quota de calcul
    gratuit (100 CU-h/mois) en continu. Pour vérifier la base : /health/base.
    """
    return {"statut": "ok"}


@app.get("/health/base", tags=["sante"])
def health_base(db: Session = Depends(get_db)):
    """Vérifie que la base répond, pour un diagnostic à la main.

    Ni contrôle de santé Render ni cron dessus : chaque appel réveille Neon.
    """
    db.execute(text("SELECT 1"))
    return {"statut": "ok", "base_de_donnees": "accessible"}


app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(utilisateurs.router, prefix="/utilisateurs", tags=["utilisateurs"])
app.include_router(recherche.router, prefix="/search", tags=["recherche"])
app.include_router(decouverte.router, prefix="/decouverte", tags=["decouverte"])
app.include_router(activite.router, prefix="/activite", tags=["activite"])
app.include_router(series.router, prefix="/series", tags=["series"])
app.include_router(films.router, prefix="/films", tags=["films"])
app.include_router(visionnage.router, tags=["visionnage"])
app.include_router(accueil.router, tags=["accueil"])
app.include_router(calendrier.router, tags=["calendrier"])
app.include_router(avis.router, prefix="/avis", tags=["avis"])
app.include_router(stats.router, prefix="/stats", tags=["stats"])
app.include_router(notifications.router, tags=["notifications"])
app.include_router(taches.router, prefix="/taches", tags=["taches"])
app.include_router(moderation.router, tags=["moderation"])
app.include_router(collection.router, tags=["collections"])
app.include_router(legal.router, tags=["legal"])
app.include_router(partage.router, tags=["partage"])
