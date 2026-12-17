# api/decouverte.py
from fastapi import APIRouter, Depends, Query

from sqlalchemy import literal, select, union_all
from sqlalchemy.orm import Session

from api.dependances import cache_partage, client_tmdb, utilisateur_courant
from db.database import get_db
from models import Film, Serie, SuivreFilm, SuivreSerie, Utilisateur
from schemas.decouverte import ExtraitFeed
from services import decouverte_service
from services.cache import Cache
from services.tmdb_client import ClientTMDB

router = APIRouter()


def _deja_suivis(utilisateur: Utilisateur = Depends(utilisateur_courant),
                 db: Session = Depends(get_db)) -> set[tuple[str, int]]:
    """(type, référence TMDB) de tout ce que la personne suit déjà.

    Dépendance synchrone : FastAPI la lance dans un thread. Appelée depuis la
    route async, la requête gelait toute l'API le temps de l'aller-retour.
    Une seule requête (UNION) : chaque aller-retour coûte ~140 ms en prod.
    """
    series = (
        select(literal("serie").label("type"), Serie.reference_tmdb)
        .join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
        .where(SuivreSerie.id_utilisateur == utilisateur.id_utilisateur))
    films = (
        select(literal("film").label("type"), Film.reference_tmdb)
        .join(SuivreFilm, SuivreFilm.id_film == Film.id_film)
        .where(SuivreFilm.id_utilisateur == utilisateur.id_utilisateur))
    return {(type_, ref) for type_, ref in db.execute(union_all(series, films))}


@router.get("/extraits", response_model=list[ExtraitFeed])
async def extraits(
    page: int = Query(1, ge=1, le=500, description="Page du feed infini (tendances TMDB)"),
    deja_suivis: set[tuple[str, int]] = Depends(_deja_suivis),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Feed de bandes-annonces (façon Reels) des titres en tendance — paginé.

    Les titres déjà suivis sont écartés : proposer en découverte une série
    qu'on suit déjà rate la cible.
    """
    return await decouverte_service.feed_extraits(tmdb, cache, page, deja_suivis)
