# tests/test_catalogue_service.py
import asyncio
from datetime import datetime, timedelta

from sqlalchemy import func, select

from models import Episode, Saison, Serie
from services import catalogue_service
from tests.faux_tmdb import REF_SERIE, SERIE_DETAIL, FauxClientTMDB


def test_upsert_deux_fois_une_seule_ligne(db):
    catalogue_service.upsert_serie(db, SERIE_DETAIL)
    catalogue_service.upsert_serie(db, {**SERIE_DETAIL, "name": "Titre corrigé"})

    series = db.scalars(select(Serie)).all()
    assert len(series) == 1
    assert series[0].titre == "Titre corrigé"
    assert {g.libelle for g in series[0].genres} == {"Drame", "Science-Fiction & Fantastique"}


def test_cache_frais_pas_de_nouvel_appel(db):
    faux = FauxClientTMDB()
    premiere = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    seconde = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))

    assert faux.compteurs["get_serie"] == 1
    assert seconde.id_serie == premiere.id_serie


def test_cache_perime_rafraichi(db):
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    serie.date_maj_cache = datetime.now() - timedelta(hours=999)
    db.commit()

    asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    assert faux.compteurs["get_serie"] == 2


def test_reference_inconnue(db):
    faux = FauxClientTMDB()
    assert asyncio.run(catalogue_service.obtenir_serie(db, faux, 999999)) is None


def test_synchronisation_saisons_episodes(db):
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    assert db.scalar(select(func.count()).select_from(Saison)) == 2
    assert db.scalar(select(func.count()).select_from(Episode)) == 4
    episode = db.scalar(select(Episode).where(Episode.reference_tmdb == 2002))
    assert episode.date_diffusion is None  # "" TMDB -> NULL


def test_synchronisation_idempotente(db):
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    assert db.scalar(select(func.count()).select_from(Saison)) == 2
    assert db.scalar(select(func.count()).select_from(Episode)) == 4


def _episodes_saison_1(faux_tmdb, monkeypatch, episodes):
    monkeypatch.setitem(faux_tmdb.SAISONS[1], "episodes", episodes)


def test_numeros_echanges_par_tmdb(db, monkeypatch):
    """Cas réel (Chicago Med S12) : TMDB échange les numéros de deux épisodes.
    L'upsert ne doit pas buter sur la contrainte (id_saison, num_episode)."""
    from tests import faux_tmdb
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    ep1, ep2 = faux_tmdb.SAISONS[1]["episodes"]
    _episodes_saison_1(faux_tmdb, monkeypatch, [
        {**ep1, "episode_number": 2}, {**ep2, "episode_number": 1}])
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    numeros = dict(db.execute(select(Episode.reference_tmdb, Episode.num_episode)).all())
    assert numeros[1001] == 2 and numeros[1002] == 1
    assert db.scalar(select(func.count()).select_from(Episode)) == 4


def test_episode_recree_sous_un_autre_id(db, monkeypatch):
    """TMDB remplace l'id d'un épisode : la ligne existante prend le nouvel id
    (l'historique qui s'y rattache est conservé), sans doublon."""
    from tests import faux_tmdb
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))
    id_avant = db.scalar(select(Episode.id_episode).where(Episode.reference_tmdb == 1002))

    ep1, ep2 = faux_tmdb.SAISONS[1]["episodes"]
    _episodes_saison_1(faux_tmdb, monkeypatch, [ep1, {**ep2, "id": 1099}])
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    assert db.scalar(select(Episode.id_episode).where(Episode.reference_tmdb == 1099)) == id_avant
    assert db.scalar(select(func.count()).select_from(Episode)) == 4


def test_saison_recreee_sous_un_autre_id(db, monkeypatch):
    """TMDB recrée une saison (nouvel id, même numéro) : pas de doublon, la
    ligne existante et ses épisodes sont conservés."""
    from tests import faux_tmdb
    faux = FauxClientTMDB()
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))
    id_avant = db.scalar(select(Saison.id_saison).where(Saison.reference_tmdb == 201))

    saisons = [dict(s) for s in faux_tmdb.SERIE_DETAIL["seasons"]]
    for s in saisons:
        if s["season_number"] == 2:
            s["id"] = 299
    monkeypatch.setitem(faux_tmdb.SERIE_DETAIL, "seasons", saisons)
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))

    assert db.scalar(select(Saison.id_saison).where(Saison.reference_tmdb == 299)) == id_avant
    assert db.scalar(select(func.count()).select_from(Saison)) == 2
    assert db.scalar(select(func.count()).select_from(Episode)) == 4
