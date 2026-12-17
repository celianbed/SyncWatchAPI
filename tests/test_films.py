# tests/test_films.py
from sqlalchemy import select

from models import SuivreFilm
from tests.faux_tmdb import REF_FILM


def _entete(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def test_fiche_film(client_connecte):
    reponse = client_connecte.get(f"/films/{REF_FILM}")
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["titre"] == "Le Grand Film"
    assert corps["duree"] == 139
    assert corps["date_sortie"] == "1999-10-15"
    assert {g["libelle"] for g in corps["genres"]} == {"Drame"}


def test_fiche_film_servie_du_cache(client_connecte, tmdb_faux):
    client_connecte.get(f"/films/{REF_FILM}")
    client_connecte.get(f"/films/{REF_FILM}")
    assert tmdb_faux.compteurs["get_film"] == 1


def test_fiche_film_inconnu(client_connecte):
    assert client_connecte.get("/films/999999").status_code == 404


def test_suivre_film(client, jeton):
    reponse = client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton))
    assert reponse.status_code == 201
    corps = reponse.json()
    assert corps["statut"] == "a_voir"
    assert corps["favori"] is False


def test_suivre_film_deux_fois(client, jeton):
    """Le second appel met à jour au lieu d'échouer : voir le test suivant."""
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton))
    reponse = client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["statut"] == "a_voir"


def test_remettre_a_voir_un_film_deja_vu(client, jeton):
    """Non-régression : à voir → vu → « À voir plus tard » répondait 409
    « Film déjà suivi », et le bouton de la fiche ne marchait plus."""
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir"})
    client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    reponse = client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                          json={"statut": "a_voir"})
    assert reponse.status_code == 200
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat["dans_a_voir"] is True


def test_ne_plus_suivre_film(client, jeton):
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton))
    assert client.delete(f"/films/{REF_FILM}/suivre",
                         headers=_entete(jeton)).status_code == 204
    assert client.delete(f"/films/{REF_FILM}/suivre",
                         headers=_entete(jeton)).status_code == 404


def test_film_vu_plusieurs_fois(client, jeton):
    premier = client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    second = client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    assert premier.status_code == second.status_code == 201
    assert premier.json()["nombre_visionnages"] == 1
    assert second.json()["nombre_visionnages"] == 2


def test_film_vu_met_le_suivi_a_jour(client, jeton, db):
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton))
    client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    suivi = db.scalar(select(SuivreFilm))
    assert suivi.statut == "vu"


def test_film_vu_sans_jeton(client):
    assert client.post(f"/films/{REF_FILM}/vu").status_code == 401


def test_etat_film_pas_vu(client, jeton):
    # film jamais vu (pas encore en cache) → deja_vu false
    reponse = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json() == {"deja_vu": False, "nombre_visionnages": 0,
                              "dans_a_voir": False, "favori": False}


def test_etat_film_vu(client, jeton):
    client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    reponse = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    assert reponse.json() == {"deja_vu": True, "nombre_visionnages": 2,
                              "dans_a_voir": False, "favori": False}


def test_etat_film_sans_jeton(client):
    assert client.get(f"/films/{REF_FILM}/vu").status_code == 401


# --- État du bouton « À voir plus tard » ---

def test_etat_signale_le_film_mis_de_cote(client, jeton):
    """Sans cette information, le bouton ne pouvait pas refléter son état."""
    avant = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert avant["dans_a_voir"] is False

    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir"})
    apres = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert apres["dans_a_voir"] is True


def test_retirer_de_la_liste_remet_le_bouton_a_zero(client, jeton):
    """Un clic malencontreux doit pouvoir se défaire."""
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir"})
    assert client.delete(f"/films/{REF_FILM}/suivre",
                         headers=_entete(jeton)).status_code == 204
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat["dans_a_voir"] is False


def test_marquer_vu_sort_le_film_de_la_liste_a_voir(client, jeton):
    """Un film qu'on vient de voir n'est plus « à voir »."""
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir"})
    client.post(f"/films/{REF_FILM}/vu", headers=_entete(jeton))
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat["deja_vu"] is True
    assert etat["dans_a_voir"] is False


# --- Favori (le cœur de la fiche) ---

def _favoris(client, jeton):
    return client.get("/utilisateurs/moi/favoris", headers=_entete(jeton)).json()


def test_mettre_un_film_en_favori_depuis_la_fiche(client, jeton):
    """Non-régression : aucune route ne permettait de mettre un film en favori,
    et la section « Favoris » du profil restait vide."""
    client.get(f"/films/{REF_FILM}", headers=_entete(jeton))  # la fiche met en cache
    reponse = client.put(f"/films/{REF_FILM}/favori", headers=_entete(jeton))
    assert reponse.status_code == 200
    assert reponse.json()["favori"] is True
    assert [f["reference_tmdb"] for f in _favoris(client, jeton)] == [REF_FILM]
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat["favori"] is True
    # un favori n'atterrit pas dans « À voir »
    assert etat["dans_a_voir"] is False
    # idempotent
    assert client.put(f"/films/{REF_FILM}/favori",
                      headers=_entete(jeton)).status_code == 200


def test_favori_film_inconnu(client, jeton):
    assert client.put("/films/999999/favori", headers=_entete(jeton)).status_code == 404


def test_favori_film_sans_jeton(client):
    assert client.put(f"/films/{REF_FILM}/favori").status_code == 401


def test_retirer_de_a_voir_garde_le_favori(client, jeton):
    """Non-régression : « Retirer de ma liste » supprimait la ligne de suivi,
    et le favori avec."""
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir", "favori": True})
    assert client.delete(f"/films/{REF_FILM}/suivre",
                         headers=_entete(jeton)).status_code == 204
    assert [f["reference_tmdb"] for f in _favoris(client, jeton)] == [REF_FILM]
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat["dans_a_voir"] is False


def test_retirer_le_favori(client, jeton, db):
    client.get(f"/films/{REF_FILM}", headers=_entete(jeton))
    client.put(f"/films/{REF_FILM}/favori", headers=_entete(jeton))
    assert client.delete(f"/films/{REF_FILM}/favori",
                         headers=_entete(jeton)).status_code == 204
    assert _favoris(client, jeton) == []
    # la ligne n'existait que pour le favori : elle disparaît
    assert db.scalar(select(SuivreFilm)) is None
    # idempotent
    assert client.delete(f"/films/{REF_FILM}/favori",
                         headers=_entete(jeton)).status_code == 204


def test_retirer_le_favori_garde_le_film_a_voir(client, jeton):
    client.post(f"/films/{REF_FILM}/suivre", headers=_entete(jeton),
                json={"statut": "a_voir", "favori": True})
    client.delete(f"/films/{REF_FILM}/favori", headers=_entete(jeton))
    etat = client.get(f"/films/{REF_FILM}/vu", headers=_entete(jeton)).json()
    assert etat == {"deja_vu": False, "nombre_visionnages": 0,
                    "dans_a_voir": True, "favori": False}
