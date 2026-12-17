# api/recherche.py
import asyncio
import logging
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.dependances import cache_partage, client_tmdb, utilisateur_courant
from core.limitation import LIMITE_EXPLORATION, LIMITE_RECHERCHE, limiteur
from db.database import get_db
from models import Utilisateur
from schemas.recherche import ResultatRecherche
from schemas.social import ResumeUtilisateur
from services import exploration_service, moderation_service, social_service
from services.cache import Cache
from services.tmdb_client import ClientTMDB

router = APIRouter()
journal = logging.getLogger(__name__)

# Durées de cache. Les résultats TMDB bougent lentement et sont identiques pour
# tous les utilisateurs : rien ici n'est personnel, donc rien de confidentiel
# ne transite par le cache.
DUREE_CACHE_RECHERCHE_S = 3600       # 1 h — les mêmes titres reviennent souvent
DUREE_CACHE_DECOUVERTE_S = 3 * 3600  # 3 h — tendances et nouveautés du moment
DUREE_CACHE_RECOMMANDATIONS_S = 24 * 3600  # 24 h — « titres proches » d'un titre

# Pages lisibles d'une liste « Voir tout » : 20 pages de 20 (40 pour une liste
# mixte) suffisent, et bornent le nombre de clés de cache.
PAGE = Query(1, ge=1, le=20)

FUSEAU = ZoneInfo("Europe/Paris")


def _mapper_multi(donnees: dict | None) -> list[ResultatRecherche]:
    """Projette une liste TMDB « multi » — les personnes sont ignorées."""
    resultats = []
    for brut in (donnees or {}).get("results", []):
        if brut.get("media_type") == "tv":
            resultats.append(ResultatRecherche.depuis_tmdb(brut, "serie"))
        elif brut.get("media_type") == "movie":
            resultats.append(ResultatRecherche.depuis_tmdb(brut, "film"))
    return resultats


def _cle_recherche(q: str) -> str:
    """Clé de cache d'une recherche.

    Normalise la casse et les espaces : « Chroniques », « chroniques » et
    « chroniques  » désignent la même recherche et doivent partager une entrée.
    La longueur de `q` est bornée par la validation de la route, donc la clé
    produite l'est aussi.
    """
    return "recherche:" + " ".join(q.lower().split())


async def _via_cache(cache: Cache, cle: str, produire, duree_s: int):
    """Renvoie la valeur en cache, sinon appelle `produire()` et la range.

    Un résultat vide ou absent (TMDB muet, panne) n'est jamais mis en cache :
    on ne veut pas figer un échec pour plusieurs heures.
    """
    donnees = await cache.lire(cle)
    if donnees is not None:
        return donnees
    donnees = await produire()
    if donnees:
        await cache.ecrire(cle, donnees, duree_s)
    return donnees


@router.get("", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_RECHERCHE)  # public + coûte un appel TMDB
async def rechercher(
    request: Request,
    q: str = Query(min_length=1, max_length=100,
                   description="Titre de série ou de film"),
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Recherche TMDB (séries + films) — les personnes sont ignorées."""
    donnees = await _via_cache(cache, _cle_recherche(q),
                               lambda: tmdb.search_multi(q),
                               DUREE_CACHE_RECHERCHE_S)
    return _mapper_multi(donnees)


@router.get("/utilisateurs", response_model=list[ResumeUtilisateur])
@limiteur.limit(LIMITE_RECHERCHE)
def rechercher_utilisateurs(
    request: Request,
    q: str = Query(min_length=1, max_length=30, description="Pseudo à rechercher"),
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Recherche d'utilisateurs par pseudo (soi-même exclu).

    Volontairement non mise en cache : le résultat dépend de l'appelant
    (exclusion de soi, état des abonnements) et porte des données de comptes.
    """
    # % et _ sont des jokers LIKE : échappés, « _ » cherche un tiret bas et
    # « % » ne liste plus tout le monde
    motif = (q.strip().replace("\\", "\\\\")
             .replace("%", "\\%").replace("_", "\\_"))
    users = db.scalars(
        select(Utilisateur).where(
            Utilisateur.pseudo.ilike(f"%{motif}%", escape="\\"),
            Utilisateur.id_utilisateur != utilisateur.id_utilisateur,
            # un blocage vaut dans les deux sens : ni l'un ni l'autre ne se trouve
            Utilisateur.id_utilisateur.not_in(
                moderation_service.ids_masques(db, utilisateur.id_utilisateur)),
            Utilisateur.statut_compte == "actif")
        .order_by(Utilisateur.pseudo).limit(20)).all()
    return social_service.resumes(db, utilisateur.id_utilisateur, list(users))


@router.get("/tendances", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def tendances(
    request: Request,
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Séries et films en tendance cette semaine — alimente l'écran découverte."""
    # page 1 : même clé qu'avant la pagination, le cache en place reste valable
    cle = "tendances" if page == 1 else f"tendances:{page}"
    donnees = await _via_cache(cache, cle, lambda: tmdb.tendances(page),
                               DUREE_CACHE_DECOUVERTE_S)
    return _mapper_multi(donnees)


@router.get("/nouveautes", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def nouveautes(
    request: Request,
    type: Literal["serie", "film"] = Query(
        description="serie = à l'antenne cette semaine, film = en salles"),
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Nouveautés du moment : séries à l'antenne ou films à l'affiche."""
    produire = (tmdb.series_a_l_antenne if type == "serie"
                else tmdb.films_a_l_affiche)
    # `type` est un Literal validé par FastAPI : la clé ne peut prendre que
    # deux valeurs, aucune entrée libre ne se retrouve dans le cache.
    cle = f"nouveautes:{type}" if page == 1 else f"nouveautes:{type}:{page}"
    donnees = await _via_cache(cache, cle, lambda: produire(page),
                               DUREE_CACHE_DECOUVERTE_S)
    return [ResultatRecherche.depuis_tmdb(brut, type)
            for brut in (donnees or {}).get("results", [])]


# --- exploration : rangées de l'accueil et listes « Voir tout » --------------

async def _liste_via_cache(cache: Cache, cle: str, produire) -> list[ResultatRecherche]:
    """Comme _via_cache, pour une liste déjà projetée en ResultatRecherche."""
    async def produire_json():
        return [r.model_dump(mode="json") for r in await produire()]
    donnees = await _via_cache(cache, cle, produire_json, DUREE_CACHE_DECOUVERTE_S)
    return [ResultatRecherche.model_validate(d) for d in donnees or []]


def _aujourdhui():
    return datetime.now(FUSEAU).date()


@router.get("/mieux-notes", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def mieux_notes(
    request: Request,
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Séries et films les mieux notés, entrelacés."""
    return await _liste_via_cache(
        cache, f"mieux-notes:{page}",
        lambda: exploration_service.mieux_notes(tmdb, page))


@router.get("/bientot", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def bientot_en_salles(
    request: Request,
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Films qui sortent bientôt en salles en France."""
    return await _liste_via_cache(
        cache, f"bientot:{page}",
        lambda: exploration_service.bientot_en_salles(tmdb, page, _aujourdhui()))


@router.get("/genre", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def par_genre(
    request: Request,
    genre: exploration_service.Genre,
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Séries et films d'un genre, les plus populaires d'abord. `genre` est
    une liste fermée : aucune entrée libre n'arrive dans la clé de cache."""
    return await _liste_via_cache(
        cache, f"genre:{genre}:{page}",
        lambda: exploration_service.par_genre(tmdb, genre, page))


@router.get("/plateforme", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def par_plateforme(
    request: Request,
    plateforme: exploration_service.Plateforme,
    page: int = PAGE,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """Séries et films récents et populaires d'une plateforme, en France."""
    return await _liste_via_cache(
        cache, f"plateforme:{plateforme}:{page}",
        lambda: exploration_service.par_plateforme(tmdb, plateforme, page, _aujourdhui()))


def _graines(utilisateur: Utilisateur = Depends(utilisateur_courant),
             db: Session = Depends(get_db)):
    """Dépendance synchrone : FastAPI la lance dans un thread, la boucle
    n'attend pas la base pendant que la route attend TMDB."""
    return exploration_service.graines_et_exclusions(db, utilisateur.id_utilisateur)


@router.get("/pour-toi", response_model=list[ResultatRecherche])
@limiteur.limit(LIMITE_EXPLORATION)
async def pour_toi(
    request: Request,
    graines=Depends(_graines),
    tmdb: ClientTMDB = Depends(client_tmdb),
    cache: Cache = Depends(cache_partage),
):
    """« Tu pourrais aimer » : titres proches de mes favoris, de mes séries en
    cours et de mes derniers films vus, sans ce que je connais déjà. Vide pour
    un compte qui ne suit encore rien.

    Rien de personnel dans le cache : seules les recommandations d'un titre y
    sont rangées, identiques pour tout le monde.
    """
    departs, exclus = graines

    async def proches(type_: str, reference: int):
        media = "tv" if type_ == "serie" else "movie"
        donnees = await _via_cache(cache, f"reco:{media}:{reference}",
                                   lambda: tmdb.similaires(media, reference),
                                   DUREE_CACHE_RECOMMANDATIONS_S)
        return [ResultatRecherche.depuis_tmdb(brut, type_)
                for brut in (donnees or {}).get("results", [])]

    reponses = await asyncio.gather(*(proches(t, r) for t, r in departs),
                                    return_exceptions=True)
    listes = []
    for (type_, reference), reponse in zip(departs, reponses):
        if isinstance(reponse, BaseException):
            # un titre en échec n'empêche pas les suggestions des autres
            journal.error("Suggestions : recommandations TMDB indisponibles pour %s %s",
                          type_, reference, exc_info=reponse)
            continue
        listes.append(reponse)
    return exploration_service.classer_suggestions(listes, exclus)
