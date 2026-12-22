# tests/test_profil.py — titres épinglés, vitrine du profil, profil par pseudo
from datetime import date

import pytest
from sqlalchemy import event, select

from models import (Serie, SuivreFilm, SuivreSerie, TitreEpingle,
                    Utilisateur, VisionnerFilm)
from tests.test_stats_detail import Historique


def _uid(db, pseudo="celian"):
    return db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == pseudo))


@pytest.fixture()
def h(db, jeton):
    return Historique(db, _uid(db))


@pytest.fixture()
def bob(client, db, inscrire):
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    return _uid(db, "bob")


class TestEpingles:
    def test_l_ordre_choisi_est_garde(self, client_connecte, db, h):
        a, b, c = (h.serie(t) for t in "ABC")
        film = h.film("F")
        r = client_connecte.put("/utilisateurs/moi/epingles", json={
            "series": [c.reference_tmdb, a.reference_tmdb, b.reference_tmdb],
            "films": [film.reference_tmdb]})
        assert r.status_code == 200, r.text
        assert [s["titre"] for s in r.json()["series"]] == ["C", "A", "B"]
        profil = client_connecte.get(f"/utilisateurs/{h.uid}").json()
        assert [s["titre"] for s in profil["vitrine"]["epingles"]["series"]] == ["C", "A", "B"]
        assert [f["titre"] for f in profil["vitrine"]["epingles"]["films"]] == ["F"]

    def test_enregistrer_remplace_tout(self, client_connecte, db, h):
        a, b = h.serie("A"), h.serie("B")
        film = h.film("F")
        client_connecte.put("/utilisateurs/moi/epingles", json={
            "series": [a.reference_tmdb, b.reference_tmdb], "films": [film.reference_tmdb]})
        # B prend le rang de A, et plus aucun film
        r = client_connecte.put("/utilisateurs/moi/epingles",
                                json={"series": [b.reference_tmdb]})
        assert [s["titre"] for s in r.json()["series"]] == ["B"]
        assert r.json()["films"] == []

    @pytest.mark.parametrize("nombre, doublon", [(4, False), (2, True)])
    def test_trois_au_plus_et_sans_doublon(self, client_connecte, h, nombre, doublon):
        refs = [h.serie(str(i)).reference_tmdb for i in range(nombre)]
        if doublon:
            refs = [refs[0], refs[0]]
        r = client_connecte.put("/utilisateurs/moi/epingles", json={"series": refs})
        assert r.status_code == 422

    def test_un_titre_inconnu_ne_casse_pas_les_epingles(self, client_connecte, db, h):
        a = h.serie("A")
        client_connecte.put("/utilisateurs/moi/epingles", json={"series": [a.reference_tmdb]})
        r = client_connecte.put("/utilisateurs/moi/epingles", json={"series": [999_999]})
        assert r.status_code == 404
        assert db.scalars(select(TitreEpingle.id_serie)).all() == [a.id_serie]

    def test_ne_plus_suivre_garde_l_epingle(self, client_connecte, db, h):
        a = h.serie("A")
        client_connecte.put("/utilisateurs/moi/epingles", json={"series": [a.reference_tmdb]})
        client_connecte.delete(f"/series/{a.reference_tmdb}/suivre")
        profil = client_connecte.get(f"/utilisateurs/{h.uid}").json()
        assert [s["titre"] for s in profil["vitrine"]["epingles"]["series"]] == ["A"]

    def test_supprimer_le_compte_efface_les_epingles(self, client_connecte, db, h):
        a = h.serie("A")
        client_connecte.put("/utilisateurs/moi/epingles", json={"series": [a.reference_tmdb]})
        assert client_connecte.delete("/utilisateurs/moi").status_code == 204
        assert db.scalars(select(TitreEpingle)).all() == []


class TestEpinglables:
    def test_les_favoris_d_abord_puis_l_alphabet(self, client_connecte, db, h):
        for titre in ("Zorro", "Alias", "Lost"):
            h.serie(titre)
        db.get(SuivreSerie, (h.uid, db.scalar(select(Serie.id_serie).where(
            Serie.titre == "Lost")))).favori = True
        db.flush()
        r = client_connecte.get("/utilisateurs/moi/epinglables", params={"type": "serie"})
        assert [s["titre"] for s in r.json()] == ["Lost", "Alias", "Zorro"]

    def test_films_vus_ou_favoris_mais_pas_a_voir(self, client_connecte, db, h, bob):
        vu, favori, a_voir, d_un_autre = (h.film(t) for t in ("Vu", "Favori", "À voir", "Bob"))
        h.film_vu(vu)
        h.film_vu(vu, le=date(2026, 1, 1))  # revu : une seule ligne
        db.add_all([
            SuivreFilm(id_utilisateur=h.uid, id_film=favori.id_film, statut="vu", favori=True),
            SuivreFilm(id_utilisateur=h.uid, id_film=a_voir.id_film, statut="a_voir"),
            SuivreFilm(id_utilisateur=bob, id_film=vu.id_film, statut="vu", favori=True),
            VisionnerFilm(id_utilisateur=bob, id_film=d_un_autre.id_film)])
        db.flush()
        r = client_connecte.get("/utilisateurs/moi/epinglables", params={"type": "film"})
        assert [f["titre"] for f in r.json()] == ["Favori", "Vu"]


class TestVitrine:
    def test_temps_total_et_trois_genres(self, client_connecte, h):
        h.vu(h.serie("S", episodes=2, duree=50, genres=["Drame", "Crime"]), 1, 2)
        h.film_vu(h.film("F", duree=120, genres=["Action", "Comédie"]))
        vitrine = client_connecte.get(f"/utilisateurs/{h.uid}").json()["vitrine"]
        assert vitrine["minutes"] == 220
        assert vitrine["genres"] == ["Action", "Comédie", "Crime"]

    def test_le_temps_est_celui_de_stats(self, client_connecte, h):
        h.vu(h.serie("S", episodes=10, duree=50), *range(1, 11), d_un_coup=True)
        vitrine = client_connecte.get(f"/utilisateurs/{h.uid}").json()["vitrine"]
        assert vitrine["minutes"] == client_connecte.get("/stats").json()["minutes_totales"] == 500

    def test_les_autres_voient_les_gouts_pas_les_heures(self, client_connecte, h, bob):
        h.uid = bob
        h.vu(h.serie("S", genres=["Drame"]), 1)
        vitrine = client_connecte.get(f"/utilisateurs/{bob}").json()["vitrine"]
        # le temps d'un genre et sa part suffiraient à retrouver le total
        assert vitrine == {"minutes": None, "genres": ["Drame"],
                           "epingles": {"series": [], "films": []}}

    def test_compte_neuf(self, client_connecte, h):
        vitrine = client_connecte.get(f"/utilisateurs/{h.uid}").json()["vitrine"]
        assert vitrine == {"minutes": 0, "genres": [], "epingles": {"series": [], "films": []}}

    def test_la_fiche_d_un_membre_tient_en_peu_de_requetes(self, client_connecte, db, h, bob):
        """Chaque requête coûte ~140 ms en prod : il y en avait dix, sans la vitrine."""
        h.uid = bob
        h.vu(h.serie("S", genres=["Drame"]), 1)
        requetes = []
        moteur = db.get_bind()
        ecoute = lambda *a: requetes.append(a[2])  # noqa: E731
        event.listen(moteur, "before_cursor_execute", ecoute)
        try:
            client_connecte.get(f"/utilisateurs/{bob}")
        finally:
            event.remove(moteur, "before_cursor_execute", ecoute)
        selections = [q for q in requetes if q.lstrip().upper().startswith(("SELECT", "WITH"))]
        # moi, elle, le blocage, les masqués, les compteurs, les genres, les épinglés
        assert len(selections) <= 7, "\n\n".join(selections)


class TestTitresEnCommun:
    def test_series_suivies_et_films_vus_par_les_deux(self, client_connecte, db, h, bob):
        lost, dark, seul = h.serie("Lost"), h.serie("Dark"), h.serie("À moi")
        heat, a_voir = h.film("Heat"), h.film("À voir")
        db.add_all([SuivreSerie(id_utilisateur=bob, id_serie=s.id_serie, statut_suivi="a_voir")
                    for s in (lost, dark)])
        # mis de côté par les deux, mais vu par personne : sa liste « À voir »
        # n'est pas publique
        db.add_all([SuivreFilm(id_utilisateur=u, id_film=a_voir.id_film, statut="a_voir")
                    for u in (h.uid, bob)])
        h.film_vu(heat)
        h.uid = bob
        h.film_vu(heat, le=date(2026, 12, 1))
        h.film_vu(heat, le=date(2026, 12, 2))  # revu : un seul titre

        titres = client_connecte.get(f"/utilisateurs/{bob}/en-commun").json()
        assert [(t["type"], t["titre"]) for t in titres] == [
            ("serie", "Dark"), ("serie", "Lost"), ("film", "Heat")]
        assert client_connecte.get(f"/utilisateurs/{bob}").json()["titres_en_commun"] == 3
        assert seul.titre not in [t["titre"] for t in titres]

    def test_rien_en_commun(self, client_connecte, h, bob):
        h.serie("Lost")
        assert client_connecte.get(f"/utilisateurs/{bob}/en-commun").json() == []
        assert client_connecte.get(f"/utilisateurs/{bob}").json()["titres_en_commun"] == 0


class TestParPseudo:
    def test_ouvre_le_profil(self, client_connecte, bob):
        r = client_connecte.get("/utilisateurs/par-pseudo/bob")
        assert r.status_code == 200
        assert r.json()["id_utilisateur"] == bob

    @pytest.mark.parametrize("pseudo", ["avis", "abonnes", "Léa du 13"])
    def test_pseudos_pieges(self, client_connecte, inscrire, pseudo):
        # « avis » et « abonnes » sont aussi des fins de route
        inscrire(pseudo=pseudo, adresse_mail="piege@example.com")
        r = client_connecte.get(f"/utilisateurs/par-pseudo/{pseudo}")
        assert r.status_code == 200, r.text
        assert r.json()["pseudo"] == pseudo

    def test_bloque_ou_inconnu_meme_reponse(self, client, client_connecte, db, h, bob):
        jeton_bob = client.post("/auth/connexion", data={
            "username": "bob", "password": "motdepasse123"}).json()["access_token"]
        client.post(f"/utilisateurs/{h.uid}/bloquer",
                    headers={"Authorization": f"Bearer {jeton_bob}"})
        bloque = client_connecte.get("/utilisateurs/par-pseudo/bob")
        inconnu = client_connecte.get("/utilisateurs/par-pseudo/personne")
        assert (bloque.status_code, bloque.json()) == (404, inconnu.json())


def test_partage_desactive_par_defaut_puis_active(client_connecte):
    assert client_connecte.get("/utilisateurs/moi").json()["profil_partage"] is False
    r = client_connecte.patch("/utilisateurs/moi", json={"profil_partage": True})
    assert r.json()["profil_partage"] is True
    # null ne touche à rien, comme pour le pseudo
    r = client_connecte.patch("/utilisateurs/moi", json={"profil_partage": None})
    assert r.json()["profil_partage"] is True
