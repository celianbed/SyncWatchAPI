# tests/test_stats_detail.py — l'écran Statistiques filtré (GET /stats/detail)
from datetime import date, datetime, timedelta
from itertools import count
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select

from models import (Acteur, Avis, CastingFilm, CastingSerie, Episode, Film,
                    Genre, Saison, Serie, SuivreSerie, Utilisateur,
                    VisionnerEpisode, VisionnerFilm)
from services import stats_service

PARIS = ZoneInfo("Europe/Paris")
AUJOURDHUI = date(2026, 12, 22)  # un mardi


@pytest.fixture(autouse=True)
def date_figee(monkeypatch):
    monkeypatch.setattr(stats_service, "_aujourdhui", lambda: AUJOURDHUI)


class Historique:
    """Fabrique un historique daté : les routes, elles, datent tout de maintenant."""

    def __init__(self, db, uid):
        self.db, self.uid, self._ref = db, uid, count(90_000)

    def serie(self, titre="Série", episodes=1, duree=50, genres=()):
        s = Serie(reference_tmdb=next(self._ref), titre=titre)
        s.genres = [self._genre(g) for g in genres]
        saison = Saison(reference_tmdb=next(self._ref), num_saison=1)
        saison.episodes = [Episode(reference_tmdb=next(self._ref), num_episode=i + 1,
                                   duree=duree) for i in range(episodes)]
        s.saisons = [saison]
        self.db.add(s)
        self.db.flush()
        self.db.add(SuivreSerie(id_utilisateur=self.uid, id_serie=s.id_serie,
                                statut_suivi="en_cours"))
        self.db.flush()
        return s

    def film(self, titre="Film", duree=120, genres=()):
        f = Film(reference_tmdb=next(self._ref), titre=titre, duree=duree)
        f.genres = [self._genre(g) for g in genres]
        self.db.add(f)
        self.db.flush()
        return f

    def _genre(self, libelle):
        g = self.db.scalar(select(Genre).where(Genre.libelle == libelle))
        if g is None:
            g = Genre(id_genre=next(self._ref), libelle=libelle)
            self.db.add(g)
            self.db.flush()
        return g

    def vu(self, serie, *numeros, le=AUJOURDHUI, heure=21, d_un_coup=False):
        """Épisodes vus un jour donné : à une minute d'écart, ou d'un seul geste."""
        episodes = serie.saisons[0].episodes
        for rang, numero in enumerate(numeros):
            instant = (le if isinstance(le, datetime)
                       else datetime(le.year, le.month, le.day, heure, tzinfo=PARIS))
            self.db.add(VisionnerEpisode(
                id_utilisateur=self.uid, id_episode=episodes[numero - 1].id_episode,
                date_visionnage=instant if d_un_coup
                else instant + timedelta(minutes=rang)))
        self.db.flush()

    def film_vu(self, film, le=AUJOURDHUI):
        self.db.add(VisionnerFilm(
            id_utilisateur=self.uid, id_film=film.id_film,
            date_visionnage=datetime(le.year, le.month, le.day, 21, tzinfo=PARIS)))
        self.db.flush()

    def note(self, note, serie):
        self.db.add(Avis(id_utilisateur=self.uid, note=note, id_serie=serie.id_serie))
        self.db.flush()


@pytest.fixture()
def h(db, jeton):
    return Historique(db, db.scalar(select(Utilisateur.id_utilisateur)
                                    .where(Utilisateur.pseudo == "celian")))


@pytest.fixture()
def detail(client_connecte):
    def _detail(periode="30j", type="tout"):
        reponse = client_connecte.get("/stats/detail",
                                      params={"periode": periode, "type": type})
        assert reponse.status_code == 200, reponse.text
        return reponse.json()
    return _detail


def il_y_a(jours):
    return AUJOURDHUI - timedelta(days=jours)


# --- périodes et types ------------------------------------------------------

def test_compte_vierge(detail):
    for periode in ("7j", "30j", "12m", "tout"):
        d = detail(periode)
        assert (d["minutes"], d["episodes"], d["films"], d["series"]) == (0, 0, 0, 0)
        assert d["titres"] == d["calendrier"] == d["genres"] == d["acteurs"] == []


def test_la_periode_borne_tout_l_ecran(h, detail):
    recente, ancienne = h.serie("Récente", genres=["Drame"]), h.serie("Ancienne", genres=["Crime"])
    h.vu(recente, 1, le=il_y_a(6))   # premier jour des « 7 jours »
    h.vu(ancienne, 1, le=il_y_a(7))  # la veille : hors période

    d = detail("7j")
    assert d["episodes"] == 1 and d["series"] == 1
    assert [t["titre"] for t in d["titres"]] == ["Récente"]
    assert [g["libelle"] for g in d["genres"]] == ["Drame"]
    assert detail("30j")["episodes"] == 2


def test_le_type_filtre_tout_l_ecran(h, detail):
    h.vu(h.serie("S", genres=["Drame"]), 1)
    h.film_vu(h.film("F", genres=["Crime"]))

    series, films = detail(type="serie"), detail(type="film")
    assert (series["episodes"], series["films"], series["minutes"]) == (1, 0, 50)
    assert (films["episodes"], films["films"], films["minutes"]) == (0, 1, 120)
    assert [g["libelle"] for g in series["genres"]] == ["Drame"]
    assert [g["libelle"] for g in films["genres"]] == ["Crime"]
    assert [j["titres"] for j in series["calendrier"]] == [["S"]]
    assert [j["titres"] for j in films["calendrier"]] == [["F"]]
    assert detail()["minutes"] == 170


def test_comparaison_avec_la_periode_d_avant(h, detail):
    s = h.serie(episodes=4)
    h.vu(s, 1, 2, le=il_y_a(1))
    h.vu(s, 3, le=il_y_a(7))   # dernier jour de la période d'avant
    h.vu(s, 4, le=il_y_a(14))  # trop vieux pour elle
    d = detail("7j")
    assert (d["minutes"], d["minutes_precedentes"]) == (100, 50)
    assert detail("tout")["minutes_precedentes"] is None


def test_tout_retombe_sur_les_totaux_du_profil(h, detail, client_connecte):
    h.vu(h.serie(episodes=9), *range(1, 10), le=il_y_a(400), d_un_coup=True)
    film = h.film()
    h.film_vu(film, le=il_y_a(3))
    h.film_vu(film, le=il_y_a(1))
    d, profil = detail("tout"), client_connecte.get("/stats").json()
    assert d["minutes"] == profil["minutes_totales"] == 9 * 50 + 2 * 120
    assert d["episodes"] == profil["episodes_vus"] == 9
    assert d["films"] == profil["films_vus"] == 1  # revu : un seul film


def test_une_soiree_apres_minuit_compte_au_jour_de_paris(h, detail):
    """00 h 30 à Paris est encore la veille en UTC, le fuseau de la base."""
    h.vu(h.serie(), 1, le=datetime(2026, 12, 22, 0, 30, tzinfo=PARIS))
    assert [j["jour"] for j in detail("7j")["calendrier"]] == ["2026-12-22"]


# --- rattrapages ------------------------------------------------------------

def test_un_rattrapage_n_est_pas_un_marathon(h, detail):
    """« J'en suis là » à l'épisode 60 le jour de l'inscription."""
    h.vu(h.serie("Rattrapée", episodes=60), *range(1, 61), d_un_coup=True)
    h.vu(h.serie("Regardée"), 1, heure=22)

    semaine = detail("7j")
    assert semaine["episodes"] == 1 and semaine["minutes"] == 50
    assert semaine["episodes_rattrapes"] == 60
    assert [t["titre"] for t in semaine["titres"]] == ["Regardée"]

    tout = detail("tout")
    assert tout["episodes"] == 61
    assert tout["titres"][0]["titre"] == "Rattrapée"
    for d in (semaine, tout):
        assert [(j["visionnages"], j["titres"]) for j in d["calendrier"]] == [
            (1, ["Regardée"])]


def test_quelques_episodes_coches_d_un_coup_restent_une_soiree(h, detail):
    h.vu(h.serie(episodes=6), *range(1, 7), d_un_coup=True)
    d = detail("7j")
    assert (d["episodes"], d["episodes_rattrapes"]) == (6, 0)


# --- calendrier -------------------------------------------------------------

def test_un_jour_dit_ce_qui_a_ete_vu(h, detail):
    h.vu(h.serie("Lost", episodes=2), 1, 2)
    h.film_vu(h.film("Heat"))
    assert detail()["calendrier"] == [{
        "jour": "2026-12-22", "visionnages": 3, "minutes": 2 * 50 + 120,
        "titres": ["Heat", "Lost"]}]


def test_le_calendrier_montre_six_mois_quelle_que_soit_la_periode(h, detail):
    s = h.serie(episodes=3)
    for numero, jours in enumerate((0, 181, 182), start=1):  # 26 semaines, puis trop vieux
        h.vu(s, numero, le=il_y_a(jours))
    for periode in ("7j", "30j", "12m", "tout"):
        assert [j["jour"] for j in detail(periode)["calendrier"]] == [
            str(il_y_a(181)), str(AUJOURDHUI)], periode


# --- goûts ------------------------------------------------------------------

def test_genres_en_part_du_temps(h, detail):
    h.vu(h.serie(duree=60, genres=["Drame", "Crime"]), 1)
    h.film_vu(h.film(duree=180, genres=["Drame"]))
    assert [(g["libelle"], g["part"]) for g in detail()["genres"]] == [
        ("Drame", 100), ("Crime", 25)]


def test_acteurs_vus_dans_plusieurs_titres(h, detail, db):
    s, f = h.serie(), h.film()
    db.add_all([Acteur(id_acteur=1, nom="Partout"), Acteur(id_acteur=2, nom="Une fois")])
    db.flush()
    db.add_all([CastingSerie(id_serie=s.id_serie, id_acteur=1),
                CastingFilm(id_film=f.id_film, id_acteur=1),
                CastingFilm(id_film=f.id_film, id_acteur=2)])
    h.vu(s, 1)
    h.film_vu(f)
    assert [(a["nom"], a["titres"]) for a in detail()["acteurs"]] == [("Partout", 2)]


# --- garde-fous -------------------------------------------------------------

def test_les_visionnages_des_autres_n_y_sont_pas(h, detail, db, inscrire):
    inscrire(pseudo="bob", adresse_mail="bob@example.com")
    id_bob = db.scalar(select(Utilisateur.id_utilisateur).where(Utilisateur.pseudo == "bob"))
    s, moi = h.serie(genres=["Drame"]), h.uid
    h.uid = id_bob
    h.vu(s, 1)
    h.uid = moi
    d = detail("tout")
    assert (d["minutes"], d["series"], d["genres"], d["calendrier"]) == (0, 0, [], [])


def test_filtres_inconnus_refuses(client_connecte):
    assert client_connecte.get("/stats/detail", params={"periode": "3j"}).status_code == 422
    assert client_connecte.get("/stats/detail", params={"type": "livre"}).status_code == 422


def test_sans_jeton(client):
    assert client.get("/stats/detail").status_code == 401


def test_nombre_de_requetes_constant(h, detail, db):
    """~140 ms par requête en prod : leur nombre ne doit pas suivre l'historique."""
    def compter():
        requetes = []
        def noter(conn, curseur, instruction, *args):
            if instruction.lstrip().upper().startswith(("SELECT", "WITH")):
                requetes.append(instruction)
        event.listen(db.get_bind(), "before_cursor_execute", noter)
        try:
            detail("12m")
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", noter)
        return len(requetes)

    vide = compter()
    for i in range(5):
        h.vu(h.serie(f"S{i}", episodes=3, genres=[f"G{i}"]), 1, 2, 3, le=il_y_a(i))
        h.film_vu(h.film(f"F{i}"), le=il_y_a(i))
    assert compter() == vide <= 5  # l'utilisateur, puis quatre pour l'écran


class TestTitresDUnGenreOuDUnActeur:
    """Ce qu'on ouvre en touchant un genre ou un acteur doit coller au chiffre affiché."""

    def test_un_genre(self, client_connecte, detail, h):
        h.vu(h.serie("Dallas", genres=["Drame"], episodes=2), 1, 2)
        h.vu(h.serie("Friends", genres=["Comédie"]), 1)
        h.film_vu(h.film("Heat", genres=["Drame"]))
        drame = next(g for g in detail()["genres"] if g["libelle"] == "Drame")
        r = client_connecte.get("/stats/titres", params={"id_genre": drame["id_genre"]})
        assert [(t["type"], t["titre"]) for t in r.json()] == [("film", "Heat"), ("serie", "Dallas")]
        assert sum(t["minutes"] for t in r.json()) == drame["minutes"]

    def test_un_acteur_et_les_memes_filtres(self, client_connecte, detail, db, h):
        ancienne, recente = h.serie("Ancienne"), h.serie("Récente")
        film = h.film("Film")
        db.add(Acteur(id_acteur=7, nom="Alba"))
        db.flush()
        db.add_all([CastingSerie(id_serie=s.id_serie, id_acteur=7, ordre=0)
                    for s in (ancienne, recente)]
                   + [CastingFilm(id_film=film.id_film, id_acteur=7, ordre=0)])
        db.flush()
        h.vu(ancienne, 1, le=AUJOURDHUI - timedelta(days=200))
        h.vu(recente, 1)
        h.film_vu(film)

        def titres(**filtres):
            r = client_connecte.get("/stats/titres", params={"id_acteur": 7, **filtres})
            return {t["titre"] for t in r.json()}

        assert titres() == {"Récente", "Film"}
        assert len(titres()) == detail()["acteurs"][0]["titres"]
        assert titres(periode="tout") == {"Ancienne", "Récente", "Film"}
        assert titres(periode="tout", type="serie") == {"Ancienne", "Récente"}

    @pytest.mark.parametrize("filtres", [{}, {"id_genre": 1, "id_acteur": 1}])
    def test_un_filtre_exactement(self, client_connecte, filtres):
        assert client_connecte.get("/stats/titres", params=filtres).status_code == 422
