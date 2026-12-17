# tests/test_exploration.py — rangées d'exploration de l'accueil : mieux notés,
# bientôt en salles, genres, plateformes, pagination et « Tu pourrais aimer ».
import logging

import pytest

from schemas.recherche import ResultatRecherche
from services import exploration_service
from tests.faux_tmdb import REF_FILM, REF_SERIE


def _h(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def _refs(reponse):
    assert reponse.status_code == 200, reponse.text
    return [(r["type"], r["reference_tmdb"]) for r in reponse.json()]


@pytest.mark.parametrize("chemin", [
    "/search/mieux-notes", "/search/bientot", "/search/genre?genre=comedie",
    "/search/plateforme?plateforme=netflix", "/search/pour-toi",
])
def test_exploration_reservee_aux_membres(client, chemin):
    assert client.get(chemin).status_code == 401


def test_mieux_notes_entrelace_series_et_films(client, jeton):
    assert _refs(client.get("/search/mieux-notes", headers=_h(jeton))) == [
        ("serie", REF_SERIE), ("film", REF_FILM)]


def test_bientot_ecarte_les_films_deja_sortis(client, jeton):
    # TMDB laisse dans /upcoming des films sortis depuis quelques jours
    assert _refs(client.get("/search/bientot", headers=_h(jeton))) == [("film", 902)]


def test_un_genre_interroge_les_genres_tmdb_de_chaque_cote(client, jeton, tmdb_faux):
    client.get("/search/genre", params={"genre": "action"}, headers=_h(jeton))
    filtres = {media: f for media, _, f in tmdb_faux.filtres_decouverte}
    assert filtres["tv"]["with_genres"] == "10759"
    assert filtres["movie"]["with_genres"] == "28|12"
    assert filtres["movie"]["vote_count.gte"] == exploration_service.VOTES_MINIMUM


def test_un_genre_sans_equivalent_serie_ne_demande_que_des_films(client, jeton, tmdb_faux):
    reponse = client.get("/search/genre", params={"genre": "horreur"}, headers=_h(jeton))
    assert _refs(reponse) == [("film", REF_FILM)]
    assert [media for media, _, _ in tmdb_faux.filtres_decouverte] == ["movie"]


def test_une_plateforme_filtre_sur_la_france(client, jeton, tmdb_faux):
    reponse = client.get("/search/plateforme", params={"plateforme": "netflix"},
                         headers=_h(jeton))
    assert _refs(reponse) == [("serie", REF_SERIE), ("film", REF_FILM)]
    for media, _, filtres in tmdb_faux.filtres_decouverte:
        assert filtres["with_watch_providers"] == 8, media
        assert filtres["watch_region"] == "FR"
    assert {m for m, _, _ in tmdb_faux.filtres_decouverte} == {"tv", "movie"}


@pytest.mark.parametrize("chemin", [
    "/search/genre?genre=inconnu", "/search/plateforme?plateforme=myspace",
    "/search/tendances?page=0", "/search/mieux-notes?page=21",
])
def test_parametres_hors_liste_refuses(client, jeton, chemin):
    # liste fermée et pages bornées : rien de libre n'arrive dans les clés de cache
    assert client.get(chemin, headers=_h(jeton)).status_code == 422


def test_la_page_demandee_part_chez_tmdb_et_a_son_cache(client, jeton, tmdb_faux):
    for page in (1, 2, 2):
        client.get("/search/genre", params={"genre": "drame", "page": page},
                   headers=_h(jeton))
    assert [page for _, page, _ in tmdb_faux.filtres_decouverte] == [1, 1, 2, 2]
    # page 2 demandée deux fois : la seconde vient du cache
    assert tmdb_faux.compteurs["decouvrir"] == 4


def test_tendances_paginees(client, jeton, tmdb_faux):
    assert client.get("/search/tendances", params={"page": 3},
                      headers=_h(jeton)).status_code == 200
    assert tmdb_faux.compteurs["tendances"] == 1


# --- « Tu pourrais aimer » ---------------------------------------------------

def _serie(ref, titre="Série"):
    return {"id": ref, "name": titre, "poster_path": None, "first_air_date": "2021-01-01"}


def _film(ref, titre="Film"):
    return {"id": ref, "title": titre, "poster_path": None, "release_date": "2021-01-01"}


@pytest.fixture()
def suivis(client, jeton):
    """Une série en cours et un film vu : deux titres de départ."""
    client.post(f"/series/{REF_SERIE}/suivre", headers=_h(jeton),
                json={"statut_suivi": "en_cours"})
    assert client.post(f"/films/{REF_FILM}/vu", headers=_h(jeton)).status_code in (200, 201)


def test_rien_a_suggerer_sans_aucun_suivi(client, jeton, tmdb_faux):
    assert client.get("/search/pour-toi", headers=_h(jeton)).json() == []
    assert tmdb_faux.compteurs["similaires"] == 0


def test_suggestions_sans_ce_que_je_connais_deja(client, jeton, tmdb_faux, suivis):
    tmdb_faux.recommandations = {
        # la série elle-même revient dans ses propres recommandations
        ("tv", REF_SERIE): {"results": [_serie(REF_SERIE), _serie(777)]},
        ("movie", REF_FILM): {"results": [_film(888)]},
    }
    assert _refs(client.get("/search/pour-toi", headers=_h(jeton))) == [
        ("serie", 777), ("film", 888)]


def test_un_titre_en_panne_n_empeche_pas_les_autres(client, jeton, tmdb_faux, suivis,
                                                    caplog):
    tmdb_faux.recommandations = {
        ("tv", REF_SERIE): {"results": [_serie(777)]},
        ("movie", REF_FILM): RuntimeError("TMDB indisponible"),
    }
    with caplog.at_level(logging.ERROR):
        assert _refs(client.get("/search/pour-toi", headers=_h(jeton))) == [("serie", 777)]
    assert "recommandations TMDB indisponibles" in caplog.text


def test_les_recommandations_d_un_titre_sont_en_cache(client, jeton, tmdb_faux, suivis):
    client.get("/search/pour-toi", headers=_h(jeton))
    client.get("/search/pour-toi", headers=_h(jeton))
    assert tmdb_faux.compteurs["similaires"] == 2  # deux titres de départ, une fois chacun


def test_une_serie_mise_de_cote_n_est_pas_un_point_de_depart(client, db, jeton):
    client.post(f"/series/{REF_SERIE}/suivre", headers=_h(jeton),
                json={"statut_suivi": "a_voir"})
    id_moi = client.get("/utilisateurs/moi", headers=_h(jeton)).json()["id_utilisateur"]
    graines, exclus = exploration_service.graines_et_exclusions(db, id_moi)
    assert graines == []
    assert exclus == {("serie", REF_SERIE)}  # mais on ne la suggère pas

    client.patch(f"/series/{REF_SERIE}/suivre", headers=_h(jeton), json={"favori": True})
    db.expire_all()
    graines, _ = exploration_service.graines_et_exclusions(db, id_moi)
    assert graines == [("serie", REF_SERIE)]


def test_un_titre_recommande_par_plusieurs_departs_passe_devant():
    def titre(ref):
        return ResultatRecherche(reference_tmdb=ref, type="film", titre=str(ref),
                                 affiche=None, date_sortie=None, note_moyenne=None)
    classes = exploration_service.classer_suggestions(
        [[titre(1), titre(2)], [titre(3), titre(2)]], exclus={("film", 3)})
    assert [t.reference_tmdb for t in classes] == [2, 1]


def test_entrelacer_alterne_et_ne_repete_pas():
    def titre(type_, ref):
        return ResultatRecherche(reference_tmdb=ref, type=type_, titre="x",
                                 affiche=None, date_sortie=None, note_moyenne=None)
    melange = exploration_service.entrelacer(
        [titre("serie", 1), titre("serie", 2), titre("serie", 3)],
        [titre("film", 1), titre("serie", 2)])
    assert [(t.type, t.reference_tmdb) for t in melange] == [
        ("serie", 1), ("film", 1), ("serie", 2), ("serie", 3)]
