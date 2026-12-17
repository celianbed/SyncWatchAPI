# tests/test_catalogue_service.py
import asyncio
from datetime import datetime, timedelta

from sqlalchemy import func, select

from models import Episode, Saison, Serie
from services import catalogue_service
from tests import faux_tmdb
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


# --- resynchronisation quotidienne : seulement les saisons vivantes ----------

def _suivie(db, faux):
    """Série suivie : tout est en cache, comme après POST /series/{id}/suivre."""
    serie = asyncio.run(catalogue_service.obtenir_serie(db, faux, REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(db, faux, serie))
    faux.compteurs.clear()
    return serie


def _resynchroniser(db, faux, serie):
    detail = asyncio.run(faux.get_serie(REF_SERIE))
    asyncio.run(catalogue_service.synchroniser_episodes(
        db, faux, serie, detail=detail, seulement_vivantes=True))


def _titre_saison(db, num):
    return db.scalar(select(Saison.titre).where(Saison.num_saison == num))


def test_resync_ne_relit_que_les_saisons_vivantes(db, monkeypatch):
    """Régression (17/12/2026) : le scan relisait les 119 saisons des séries
    suivies, dont 25 de Watch What Happens Live, et durait 4 min 30. S1, sortie
    en 2020 et complète, n'est plus relue ; S2 a un épisode sans date : elle l'est."""
    faux = FauxClientTMDB()
    serie = _suivie(db, faux)
    monkeypatch.setitem(faux_tmdb.SAISONS[1], "name", "S1 renommée")
    monkeypatch.setitem(faux_tmdb.SAISONS[2], "name", "S2 renommée")

    _resynchroniser(db, faux, serie)

    assert faux.compteurs["get_saison"] == 1
    assert _titre_saison(db, 1) == "Saison 1"
    assert _titre_saison(db, 2) == "S2 renommée"


def test_resync_relit_une_saison_dont_le_nombre_d_episodes_change(db, monkeypatch):
    """TMDB ajoute un épisode à une vieille saison : elle est relue."""
    faux = FauxClientTMDB()
    serie = _suivie(db, faux)
    monkeypatch.setitem(faux_tmdb.SAISONS[1], "episodes", [
        *faux_tmdb.SAISONS[1]["episodes"],
        {"id": 1003, "episode_number": 3, "name": "Bonus", "overview": "",
         "runtime": 40, "air_date": "2020-01-24", "still_path": None}])
    monkeypatch.setitem(SERIE_DETAIL, "seasons", [
        {"id": 101, "season_number": 1, "episode_count": 3},
        {"id": 201, "season_number": 2, "episode_count": 2}])

    _resynchroniser(db, faux, serie)

    assert db.scalar(select(Episode).where(Episode.reference_tmdb == 1003)) is not None


def test_resync_relit_une_nouvelle_saison(db, monkeypatch):
    faux = FauxClientTMDB()
    serie = _suivie(db, faux)
    monkeypatch.setitem(faux_tmdb.SAISONS, 3, {
        "id": 301, "season_number": 3, "name": "Saison 3", "poster_path": None,
        "air_date": "", "episodes": [
            {"id": 3001, "episode_number": 1, "name": "Ouverture", "overview": "",
             "runtime": None, "air_date": "", "still_path": None}]})
    monkeypatch.setitem(SERIE_DETAIL, "seasons", [
        *SERIE_DETAIL["seasons"], {"id": 301, "season_number": 3, "episode_count": 1}])

    _resynchroniser(db, faux, serie)

    assert _titre_saison(db, 3) == "Saison 3"
    assert db.scalar(select(Episode).where(Episode.reference_tmdb == 3001)) is not None


def test_resync_relit_une_saison_sortie_recemment(db, monkeypatch, aujourdhui):
    """Un épisode sorti il y a dix jours : TMDB peut encore corriger sa date,
    son titre, sa numérotation (cas Chicago Med). La saison est relue."""
    monkeypatch.setitem(faux_tmdb.SAISONS[1]["episodes"][1], "air_date",
                        (aujourdhui - timedelta(days=10)).isoformat())
    faux = FauxClientTMDB()
    serie = _suivie(db, faux)

    _resynchroniser(db, faux, serie)

    assert faux.compteurs["get_saison"] == 2
