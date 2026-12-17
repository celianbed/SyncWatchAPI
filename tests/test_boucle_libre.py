# tests/test_boucle_libre.py — les routes async ne gèlent pas l'API
#
# Mesuré avant correction (requêtes SQL sur la boucle, ~140 ms chacune en
# prod) : suivre une série 25, fiche jamais vue 11, film vu 11, suivre un
# film 7, fiche déjà en cache 3. Toute l'API attendait pendant ce temps.
from sqlalchemy import select

from models import Utilisateur
from tests.faux_tmdb import REF_FILM, REF_SERIE
from tests.sonde_boucle import sql_sur_la_boucle


def _h(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def _verifier(appel, statut_attendu):
    with sql_sur_la_boucle() as sur_la_boucle:
        reponse = appel()
    assert reponse.status_code == statut_attendu, reponse.text
    assert sur_la_boucle == []
    return reponse


def test_fiche_serie_jamais_vue_puis_en_cache(client, jeton):
    for _ in range(2):  # import depuis TMDB, puis lecture du cache
        r = _verifier(lambda: client.get(f"/series/{REF_SERIE}", headers=_h(jeton)), 200)
        assert r.json()["genres"]  # chargés à la demande : dans le thread aussi


def test_fiche_film_jamais_vue_puis_en_cache(client, jeton):
    for _ in range(2):
        r = _verifier(lambda: client.get(f"/films/{REF_FILM}", headers=_h(jeton)), 200)
        assert r.json()["titre"]


def test_suivre_une_serie(client, jeton):
    r = _verifier(lambda: client.post(f"/series/{REF_SERIE}/suivre", headers=_h(jeton)), 201)
    assert r.json()["statut_suivi"]
    _verifier(lambda: client.post(f"/series/{REF_SERIE}/suivre", headers=_h(jeton)), 409)
    # les épisodes ont bien été enregistrés
    saisons = client.get(f"/series/{REF_SERIE}/saisons", headers=_h(jeton)).json()
    assert saisons and saisons[0]["episodes"]


def test_suivre_un_film_puis_le_resuivre(client, jeton):
    _verifier(lambda: client.post(f"/films/{REF_FILM}/suivre", headers=_h(jeton)), 201)
    _verifier(lambda: client.post(f"/films/{REF_FILM}/suivre", headers=_h(jeton),
                                  json={"statut": "a_voir"}), 200)


def test_marquer_un_film_vu(client, jeton):
    r = _verifier(lambda: client.post(f"/films/{REF_FILM}/vu", headers=_h(jeton)), 201)
    assert r.json()["nombre_visionnages"] == 1


def test_recommander(client, db, jeton, inscrire):
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    id_bob = db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == "bob"))
    client.post(f"/utilisateurs/{id_bob}/abonner", headers=_h(jeton))
    _verifier(lambda: client.post(f"/utilisateurs/{id_bob}/recommander", headers=_h(jeton),
                                  json={"reference_tmdb": REF_FILM, "type": "film"}), 201)
