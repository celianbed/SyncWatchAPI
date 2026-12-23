# tests/test_visionnage.py — épisodes/saisons vus, prochain épisode, accueil
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from models import Episode, Saison, SuivreSerie, VisionnerEpisode
from tests.faux_tmdb import REF_SERIE


def _entete(jeton):
    return {"Authorization": f"Bearer {jeton}"}


@pytest.fixture()
def serie_suivie(client, jeton, db):
    """Série suivie en cours (donc saisons + épisodes en cache) ; renvoie les ids utiles."""
    client.post(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                json={"statut_suivi": "en_cours"})
    lignes = db.execute(
        select(Episode.id_episode, Saison.id_saison, Saison.num_saison, Episode.num_episode)
        .join(Saison, Episode.id_saison == Saison.id_saison)
        .order_by(Saison.num_saison, Episode.num_episode)).all()
    return {
        "episodes": [ligne.id_episode for ligne in lignes],  # S1E1, S1E2, S2E1, S2E2
        "saisons": sorted({ligne.id_saison for ligne in lignes}),
    }


def test_marquer_episode_vu(client, jeton, serie_suivie):
    reponse = client.post(f"/episodes/{serie_suivie['episodes'][0]}/vu",
                          headers=_entete(jeton))
    assert reponse.status_code == 201
    assert reponse.json()["nombre_revisionnage"] == 0


def test_revisionnage_compte(client, jeton, serie_suivie):
    id_episode = serie_suivie["episodes"][0]
    client.post(f"/episodes/{id_episode}/vu", headers=_entete(jeton))
    reponse = client.post(f"/episodes/{id_episode}/vu", headers=_entete(jeton))
    assert reponse.json()["nombre_revisionnage"] == 1


def test_episode_inconnu(client, jeton):
    assert client.post("/episodes/999999/vu", headers=_entete(jeton)).status_code == 404


def test_retirer_episode_vu(client, jeton, serie_suivie):
    id_episode = serie_suivie["episodes"][0]
    client.post(f"/episodes/{id_episode}/vu", headers=_entete(jeton))
    assert client.delete(f"/episodes/{id_episode}/vu",
                         headers=_entete(jeton)).status_code == 204
    assert client.delete(f"/episodes/{id_episode}/vu",
                         headers=_entete(jeton)).status_code == 404


def test_marquer_saison_vue(client, jeton, serie_suivie):
    id_saison_1 = serie_suivie["saisons"][0]
    reponse = client.post(f"/saisons/{id_saison_1}/vu", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["episodes_marques"] == 2

    # déjà tout vu : rien de nouveau à marquer
    reponse = client.post(f"/saisons/{id_saison_1}/vu", headers=_entete(jeton))
    assert reponse.json()["episodes_marques"] == 0


def test_saison_avec_episode_non_diffuse(client, jeton, serie_suivie):
    # S2E2 n'a pas de date de diffusion : seul S2E1 est marquable
    id_saison_2 = serie_suivie["saisons"][1]
    reponse = client.post(f"/saisons/{id_saison_2}/vu", headers=_entete(jeton))
    assert reponse.json()["episodes_marques"] == 1


def test_retirer_saison_vue(client, jeton, serie_suivie):
    id_saison_1 = serie_suivie["saisons"][0]
    client.post(f"/saisons/{id_saison_1}/vu", headers=_entete(jeton))

    reponse = client.delete(f"/saisons/{id_saison_1}/vu", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["episodes_retires"] == 2

    # idempotent : re-défaire ne retire plus rien, et n'est pas une erreur
    reponse = client.delete(f"/saisons/{id_saison_1}/vu", headers=_entete(jeton))
    assert reponse.json()["episodes_retires"] == 0

    saisons = client.get(f"/series/{REF_SERIE}/saisons", headers=_entete(jeton)).json()
    assert all(e["vu"] is False for e in saisons[0]["episodes"])


def test_retirer_saison_vue_ne_touche_pas_les_autres(client, jeton, serie_suivie):
    saison_1, saison_2 = serie_suivie["saisons"]
    client.post(f"/saisons/{saison_1}/vu", headers=_entete(jeton))
    client.post(f"/saisons/{saison_2}/vu", headers=_entete(jeton))

    client.delete(f"/saisons/{saison_2}/vu", headers=_entete(jeton))

    saisons = client.get(f"/series/{REF_SERIE}/saisons", headers=_entete(jeton)).json()
    assert [e["vu"] for e in saisons[0]["episodes"]] == [True, True]
    assert [e["vu"] for e in saisons[1]["episodes"]] == [False, False]


def test_retirer_saison_inconnue(client, jeton):
    assert client.delete("/saisons/999999/vu",
                         headers=_entete(jeton)).status_code == 404


def test_saisons_de_la_serie(client, jeton, serie_suivie):
    reponse = client.get(f"/series/{REF_SERIE}/saisons", headers=_entete(jeton))
    assert reponse.status_code == 200
    saisons = reponse.json()
    assert [s["num_saison"] for s in saisons] == [1, 2]
    assert [e["num_episode"] for e in saisons[0]["episodes"]] == [1, 2]
    assert all(e["vu"] is False for s in saisons for e in s["episodes"])


def test_saisons_portent_l_etat_vu_de_chacun(client, jeton, serie_suivie):
    # l'app en a besoin pour afficher une progression exacte : la déduction
    # « tout ce qui précède le prochain épisode est vu » devient fausse dès
    # qu'un épisode est dé-marqué au milieu.
    client.post(f"/episodes/{serie_suivie['episodes'][1]}/vu", headers=_entete(jeton))

    saisons = client.get(f"/series/{REF_SERIE}/saisons", headers=_entete(jeton)).json()
    assert [e["vu"] for e in saisons[0]["episodes"]] == [False, True]


def test_saisons_demandent_une_authentification(client, serie_suivie):
    assert client.get(f"/series/{REF_SERIE}/saisons").status_code == 401


def test_accueil(client, jeton, serie_suivie):
    reponse = client.get("/accueil", headers=_entete(jeton))
    assert reponse.status_code == 200
    entrees = reponse.json()
    assert len(entrees) == 1
    assert entrees[0]["serie"]["reference_tmdb"] == REF_SERIE
    episode = entrees[0]["episode"]
    assert (episode["num_saison"], episode["num_episode"]) == (1, 1)
    assert episode["deja_diffuse"] is True


def test_accueil_date_le_dernier_episode_coche(client, jeton, serie_suivie, db):
    """L'app éclaire l'accueil avec la série qu'on regarde en ce moment."""
    def derniere_vue():
        return client.get("/accueil", headers=_entete(jeton)).json()[0]["derniere_vue"]

    assert derniere_vue() is None  # suivie, mais rien de coché
    for id_episode in serie_suivie["episodes"][:2]:
        client.post(f"/episodes/{id_episode}/vu", headers=_entete(jeton))
    # la plus récente des deux dates, et pas celle du premier épisode
    recente = datetime(2026, 12, 20, 21, 30, tzinfo=timezone.utc)
    for id_episode, date in zip(serie_suivie["episodes"],
                                (recente, recente - timedelta(days=3))):
        db.execute(update(VisionnerEpisode)
                   .where(VisionnerEpisode.id_episode == id_episode)
                   .values(date_visionnage=date))
    db.flush()
    assert datetime.fromisoformat(derniere_vue()) == recente


def test_accueil_ne_regarde_pas_les_episodes_des_autres(
        client, jeton, inscrire, serie_suivie):
    inscrire(adresse_mail="lea@example.com", pseudo="lea")
    jeton_lea = client.post("/auth/connexion", data={
        "username": "lea", "password": "motdepasse123"}).json()["access_token"]
    vu = client.post(f"/episodes/{serie_suivie['episodes'][0]}/vu",
                     headers=_entete(jeton_lea))
    assert vu.status_code == 201
    entree = client.get("/accueil", headers=_entete(jeton)).json()[0]
    assert entree["derniere_vue"] is None


def test_accueil_serie_a_jour(client, jeton, serie_suivie):
    # tout le diffusé est vu -> plus rien à proposer ce soir
    for id_saison in serie_suivie["saisons"]:
        client.post(f"/saisons/{id_saison}/vu", headers=_entete(jeton))
    assert client.get("/accueil", headers=_entete(jeton)).json() == []


def test_accueil_ignore_les_suivis_inactifs(client, jeton, serie_suivie):
    client.patch(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                 json={"statut_suivi": "abandonnee"})
    assert client.get("/accueil", headers=_entete(jeton)).json() == []


def test_accueil_sans_jeton(client):
    assert client.get("/accueil").status_code == 401


def _statut(db):
    db.expire_all()
    return db.scalar(select(SuivreSerie.statut_suivi))


def _a_voir_plus_tard(client, jeton, serie_suivie):
    client.patch(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                 json={"statut_suivi": "a_voir"})


def test_accueil_ignore_les_series_a_voir_plus_tard(client, jeton, serie_suivie):
    _a_voir_plus_tard(client, jeton, serie_suivie)
    assert client.get("/accueil", headers=_entete(jeton)).json() == []


def test_cocher_un_episode_commence_la_serie(client, db, jeton, serie_suivie):
    _a_voir_plus_tard(client, jeton, serie_suivie)
    client.post(f"/episodes/{serie_suivie['episodes'][0]}/vu", headers=_entete(jeton))
    assert _statut(db) == "en_cours"
    entrees = client.get("/accueil", headers=_entete(jeton)).json()
    assert [(e["episode"]["num_saison"], e["episode"]["num_episode"]) for e in entrees] == [(1, 2)]


def test_cocher_une_saison_commence_la_serie(client, db, jeton, serie_suivie):
    _a_voir_plus_tard(client, jeton, serie_suivie)
    client.post(f"/saisons/{serie_suivie['saisons'][0]}/vu", headers=_entete(jeton))
    assert _statut(db) == "en_cours"


def test_cocher_un_episode_ne_touche_pas_un_choix_explicite(client, db, jeton, serie_suivie):
    for statut in ("terminee", "en_pause", "abandonnee"):
        client.patch(f"/series/{REF_SERIE}/suivre", headers=_entete(jeton),
                     json={"statut_suivi": statut})
        client.post(f"/episodes/{serie_suivie['episodes'][0]}/vu", headers=_entete(jeton))
        assert _statut(db) == statut


# --- « J'en suis là » ---

def _jusqu_ici(client, jeton, id_episode):
    return client.post(f"/episodes/{id_episode}/vu-jusqu-ici", headers=_entete(jeton))


def _vus(db):
    return set(db.scalars(select(VisionnerEpisode.id_episode)))


def test_jusqu_ici_marque_les_saisons_precedentes(client, db, jeton, serie_suivie):
    s1e1, s1e2, s2e1, _ = serie_suivie["episodes"]
    reponse = _jusqu_ici(client, jeton, s2e1)
    assert reponse.status_code == 200
    assert reponse.json()["episodes_marques"] == 3
    assert _vus(db) == {s1e1, s1e2, s2e1}


def test_jusqu_ici_ne_marque_rien_apres(client, db, jeton, serie_suivie):
    # S1E2 a un numéro plus grand que S2E1 : comparer les seuls numéros
    # d'épisode, sans la saison, se tromperait
    s1e1, *_ = serie_suivie["episodes"]
    _jusqu_ici(client, jeton, s1e1)
    assert _vus(db) == {s1e1}


def test_jusqu_ici_garde_les_revisionnages(client, db, jeton, serie_suivie):
    s1e1, s1e2, *_ = serie_suivie["episodes"]
    for _ in range(2):
        client.post(f"/episodes/{s1e1}/vu", headers=_entete(jeton))

    assert _jusqu_ici(client, jeton, s1e2).json()["episodes_marques"] == 1
    assert _jusqu_ici(client, jeton, s1e2).json()["episodes_marques"] == 0
    db.expire_all()
    assert db.scalar(select(VisionnerEpisode.nombre_revisionnage)
                     .where(VisionnerEpisode.id_episode == s1e1)) == 1


def test_jusqu_ici_saute_les_episodes_non_diffuses(client, db, jeton, serie_suivie):
    *diffuses, s2e2 = serie_suivie["episodes"]
    _jusqu_ici(client, jeton, s2e2)  # S2E2 n'a pas de date
    assert _vus(db) == set(diffuses)


def test_jusqu_ici_laisse_les_hors_serie_a_part(client, db, jeton, serie_suivie):
    s1e1, s1e2, *_ = serie_suivie["episodes"]
    modele = db.get(Episode, s1e1)
    id_serie = db.get(Saison, modele.id_saison).id_serie
    hors_serie = Saison(id_serie=id_serie, num_saison=0, reference_tmdb=901)
    db.add(hors_serie)
    db.flush()
    bonus = Episode(id_saison=hors_serie.id_saison, num_episode=1, reference_tmdb=9001,
                    date_diffusion=modele.date_diffusion)
    db.add(bonus)
    db.commit()
    id_bonus = bonus.id_episode

    _jusqu_ici(client, jeton, s1e2)
    assert _vus(db) == {s1e1, s1e2}
    _jusqu_ici(client, jeton, id_bonus)
    assert _vus(db) == {s1e1, s1e2, id_bonus}


def test_jusqu_ici_commence_la_serie(client, db, jeton, serie_suivie):
    _a_voir_plus_tard(client, jeton, serie_suivie)
    _jusqu_ici(client, jeton, serie_suivie["episodes"][0])
    assert _statut(db) == "en_cours"


def test_jusqu_ici_episode_inconnu(client, jeton):
    assert _jusqu_ici(client, jeton, 999999).status_code == 404


def test_jusqu_ici_demande_une_authentification(client, serie_suivie):
    assert client.post(
        f"/episodes/{serie_suivie['episodes'][0]}/vu-jusqu-ici").status_code == 401
