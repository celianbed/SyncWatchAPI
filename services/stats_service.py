# services/stats_service.py — l'écran Statistiques : totaux, activité, goûts.
#
# Une requête SQL coûte environ 140 ms en prod : l'activité est donc lue en une
# fois, agrégée par jour, et tout ce qui en découle (totaux, comparaison,
# calendrier) se calcule ici, en Python.
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import (ARRAY, Integer, case, cast, func, literal, null, select,
                        union_all)
from sqlalchemy.orm import Session

from models import (Acteur, CastingFilm, CastingSerie, Episode, Film, Genre,
                    Saison, Serie, VisionnerEpisode, VisionnerFilm,
                    categoriser_film, categoriser_serie)
from schemas.stats import (ActeurRegarde, GenreRegarde, JourActif, StatsDetail,
                           TitreRegarde)
from services.notification_service import FUSEAU_UTILISATEURS

# « J'en suis là » et « saison vue » datent tous leurs épisodes du même instant
# (now() est figé dans une transaction). Au-delà de ce nombre, ce n'est pas une
# soirée devant l'écran mais un rattrapage de l'historique. En dessous, on garde :
# regarder trois épisodes puis tout cocher d'un geste est un vrai visionnage.
SEUIL_RATTRAPAGE = 6

SEMAINES_CALENDRIER = 26
NB_TITRES, NB_GENRES, NB_ACTEURS = 10, 6, 10
NB_GENRES_PROFIL = 3
MAX_TITRES_LISTE = 300


@dataclass
class _Jour:
    """Ce qui a été vu un jour donné, rattrapages à part."""

    episodes: int = 0
    minutes_episodes: int = 0
    rattrapes: int = 0
    minutes_rattrapees: int = 0
    films: int = 0
    minutes_films: int = 0
    ids_films: set[int] = field(default_factory=set)
    titres: set[str] = field(default_factory=set)  # sur la durée du calendrier

    @property
    def visionnages(self) -> int:
        return self.episodes + self.films

    @property
    def minutes(self) -> int:
        return self.minutes_episodes + self.minutes_films


def _aujourdhui() -> date:
    """Le jour qu'il est pour les utilisateurs. Figé dans les tests."""
    return datetime.now(FUSEAU_UTILISATEURS).date()


def _minuit(jour: date) -> datetime:
    return datetime.combine(jour, time.min, FUSEAU_UTILISATEURS)


def _un_an_avant(jour: date) -> date:
    try:
        return jour.replace(year=jour.year - 1)
    except ValueError:  # 29 février
        return jour.replace(year=jour.year - 1, day=28)


def _plus_mois(premier: date, n: int) -> date:
    """Le 1er du mois situé n mois après `premier` (n peut être négatif)."""
    rang = premier.year * 12 + premier.month - 1 + n
    return date(rang // 12, rang % 12 + 1, 1)


def _bornes(periode: str, aujourdhui: date) -> tuple[date | None, date | None, date | None]:
    """(début, début de la période d'avant, fin de la période d'avant), inclus."""
    if periode == "tout":
        return None, None, None
    if periode == "12m":
        debut = _plus_mois(aujourdhui.replace(day=1), -11)
        return debut, _un_an_avant(debut), _un_an_avant(aujourdhui)
    jours = 7 if periode == "7j" else 30
    debut = aujourdhui - timedelta(days=jours - 1)
    return debut, debut - timedelta(days=jours), debut - timedelta(days=1)


def _episodes_vus(uid: int):
    """Épisodes vus, chacun marqué « rattrapé » ou non."""
    return (select(VisionnerEpisode.id_episode, VisionnerEpisode.date_visionnage,
                   (func.count().over(partition_by=VisionnerEpisode.date_visionnage)
                    > SEUIL_RATTRAPAGE).label("rattrape"))
            .where(VisionnerEpisode.id_utilisateur == uid).subquery())


def _jours(db: Session, uid: int, type_: str,
           debut_calendrier: date) -> dict[date, _Jour]:
    """L'activité jour par jour, à l'heure de Paris : tout l'historique, une requête.
    Les titres vus ne sont lus que pour les jours du calendrier."""
    def jour_paris(colonne):
        return func.date(func.timezone(str(FUSEAU_UTILISATEURS), colonne))

    requetes = []
    if type_ != "film":
        vus = _episodes_vus(uid)
        duree = func.coalesce(Episode.duree, 0)
        jour = jour_paris(vus.c.date_visionnage)
        requetes.append(
            select(jour.label("jour"), literal(False).label("est_film"),
                   func.count().filter(~vus.c.rattrape).label("n"),
                   func.coalesce(func.sum(duree).filter(~vus.c.rattrape), 0).label("minutes"),
                   func.count().filter(vus.c.rattrape).label("n_rattrapes"),
                   func.coalesce(func.sum(duree).filter(vus.c.rattrape), 0)
                   .label("minutes_rattrapees"),
                   cast(null(), ARRAY(Integer)).label("ids"),
                   func.array_agg(Serie.titre.distinct())
                   .filter(~vus.c.rattrape, jour >= debut_calendrier).label("titres"))
            .join(Episode, Episode.id_episode == vus.c.id_episode)
            .join(Saison, Saison.id_saison == Episode.id_saison)
            .join(Serie, Serie.id_serie == Saison.id_serie)
            .group_by(jour))
    if type_ != "serie":
        jour = jour_paris(VisionnerFilm.date_visionnage)
        requetes.append(
            select(jour.label("jour"), literal(True).label("est_film"),
                   func.count().label("n"),
                   func.coalesce(func.sum(Film.duree), 0).label("minutes"),
                   literal(0).label("n_rattrapes"),
                   literal(0).label("minutes_rattrapees"),
                   func.array_agg(VisionnerFilm.id_film).label("ids"),
                   func.array_agg(Film.titre.distinct())
                   .filter(jour >= debut_calendrier).label("titres"))
            .join(Film, Film.id_film == VisionnerFilm.id_film)
            .where(VisionnerFilm.id_utilisateur == uid)
            .group_by(jour))

    jours: dict[date, _Jour] = defaultdict(_Jour)
    for ligne in db.execute(union_all(*requetes)):
        j = jours[ligne.jour]
        j.titres.update(ligne.titres or ())
        if ligne.est_film:
            j.films, j.minutes_films = ligne.n, ligne.minutes
            j.ids_films = set(ligne.ids)
        else:
            j.episodes, j.minutes_episodes = ligne.n, ligne.minutes
            j.rattrapes, j.minutes_rattrapees = (ligne.n_rattrapes,
                                                 ligne.minutes_rattrapees)
    return dict(jours)


def _calendrier(jours: dict[date, _Jour], debut: date) -> list[JourActif]:
    """Les jours où quelque chose a été vu, du plus ancien au plus récent."""
    return [JourActif(jour=jour, visionnages=v.visionnages, minutes=v.minutes,
                      titres=sorted(v.titres))
            for jour, v in sorted(jours.items()) if jour >= debut and v.visionnages]


def _titres_vus(uid: int, type_: str, debut: date | None):
    """(séries, films) vus sur la période, avec minutes et nombre de visionnages.
    None pour le type écarté par le filtre."""
    series = films = None
    if type_ != "film":
        vus = _episodes_vus(uid)
        requete = (
            select(Saison.id_serie,
                   func.coalesce(func.sum(Episode.duree), 0).label("minutes"),
                   func.count().label("n"))
            .select_from(vus)
            .join(Episode, Episode.id_episode == vus.c.id_episode)
            .join(Saison, Saison.id_saison == Episode.id_saison)
            .group_by(Saison.id_serie))
        if debut is not None:
            requete = requete.where(vus.c.date_visionnage >= _minuit(debut),
                                    ~vus.c.rattrape)
        series = requete.cte("series_vues")
    if type_ != "serie":
        requete = (
            select(VisionnerFilm.id_film,
                   func.coalesce(func.sum(Film.duree), 0).label("minutes"),
                   func.count().label("n"))
            .join(Film, Film.id_film == VisionnerFilm.id_film)
            .where(VisionnerFilm.id_utilisateur == uid)
            .group_by(VisionnerFilm.id_film))
        if debut is not None:
            requete = requete.where(VisionnerFilm.date_visionnage >= _minuit(debut))
        films = requete.cte("films_vus")
    return series, films


def _titres(db: Session, series, films, limite: int = NB_TITRES,
            id_genre: int | None = None,
            id_acteur: int | None = None) -> tuple[int, list[TitreRegarde]]:
    """(nombre de séries regardées, titres les plus regardés), au besoin d'un
    seul genre ou d'un seul acteur."""
    parties = []
    if series is not None:
        partie = (
            select(literal("serie").label("type"), Serie.reference_tmdb, Serie.titre,
                   Serie.affiche, series.c.minutes, series.c.n)
            .join(series, series.c.id_serie == Serie.id_serie))
        if id_genre is not None:
            partie = partie.where(Serie.id_serie.in_(
                select(categoriser_serie.c.id_serie)
                .where(categoriser_serie.c.id_genre == id_genre)))
        if id_acteur is not None:
            partie = partie.where(Serie.id_serie.in_(
                select(CastingSerie.id_serie)
                .where(CastingSerie.id_acteur == id_acteur)))
        parties.append(partie)
    if films is not None:
        partie = (
            select(literal("film").label("type"), Film.reference_tmdb, Film.titre,
                   Film.affiche, films.c.minutes, films.c.n)
            .join(films, films.c.id_film == Film.id_film))
        if id_genre is not None:
            partie = partie.where(Film.id_film.in_(
                select(categoriser_film.c.id_film)
                .where(categoriser_film.c.id_genre == id_genre)))
        if id_acteur is not None:
            partie = partie.where(Film.id_film.in_(
                select(CastingFilm.id_film)
                .where(CastingFilm.id_acteur == id_acteur)))
        parties.append(partie)
    t = union_all(*parties).subquery()
    lignes = db.execute(
        select(t, func.sum(case((t.c.type == "serie", 1), else_=0)).over()
               .label("nb_series"))
        .order_by(t.c.minutes.desc(), t.c.n.desc(), t.c.titre)
        .limit(limite)).all()
    return (lignes[0].nb_series if lignes else 0), [
        TitreRegarde(type=l.type, reference_tmdb=l.reference_tmdb, titre=l.titre,
                     affiche=l.affiche, minutes=l.minutes, visionnages=l.n)
        for l in lignes]


def _requete_genres(series, films, limite: int):
    """Les genres où l'on passe le plus de temps, avec ce temps."""
    parties = []
    if series is not None:
        parties.append(select(categoriser_serie.c.id_genre, series.c.minutes)
                       .join(series, series.c.id_serie == categoriser_serie.c.id_serie))
    if films is not None:
        parties.append(select(categoriser_film.c.id_genre, films.c.minutes)
                       .join(films, films.c.id_film == categoriser_film.c.id_film))
    t = union_all(*parties).subquery()
    minutes = func.sum(t.c.minutes)
    return (select(Genre.id_genre, Genre.libelle, minutes.label("minutes"))
            .join(t, t.c.id_genre == Genre.id_genre)
            .group_by(Genre.id_genre).having(minutes > 0)
            .order_by(minutes.desc(), Genre.libelle).limit(limite))


def _genres(db: Session, series, films, minutes_totales: int) -> list[GenreRegarde]:
    return [GenreRegarde(id_genre=l.id_genre, libelle=l.libelle, minutes=l.minutes,
                         part=round(100 * l.minutes / minutes_totales))
            for l in db.execute(_requete_genres(series, films, NB_GENRES))]


def _acteurs(db: Session, series, films) -> list[ActeurRegarde]:
    """Ceux qu'on retrouve dans au moins deux titres : dans un seul, c'est le
    casting de ce titre, pas une préférence."""
    parties = []
    if series is not None:
        parties.append(select(CastingSerie.id_acteur, series.c.minutes)
                       .join(series, series.c.id_serie == CastingSerie.id_serie))
    if films is not None:
        parties.append(select(CastingFilm.id_acteur, films.c.minutes)
                       .join(films, films.c.id_film == CastingFilm.id_film))
    t = union_all(*parties).subquery()
    lignes = db.execute(
        select(Acteur.id_acteur, Acteur.nom, Acteur.photo, func.count().label("titres"))
        .join(t, t.c.id_acteur == Acteur.id_acteur)
        .group_by(Acteur.id_acteur).having(func.count() >= 2)
        .order_by(func.count().desc(), func.sum(t.c.minutes).desc(), Acteur.nom)
        .limit(NB_ACTEURS))
    return [ActeurRegarde(id_acteur=l.id_acteur, nom=l.nom, photo=l.photo,
                          titres=l.titres) for l in lignes]


def titres(db: Session, uid: int, periode: str, type_: str,
           id_genre: int | None, id_acteur: int | None) -> list[TitreRegarde]:
    """Les titres derrière un genre ou un acteur des stats, mêmes filtres que
    l'écran : le compte annoncé et la liste ouverte doivent concorder."""
    debut, _, _ = _bornes(periode, _aujourdhui())
    series_vues, films_vus = _titres_vus(uid, type_, debut)
    return _titres(db, series_vues, films_vus, MAX_TITRES_LISTE, id_genre, id_acteur)[1]


def genres_favoris(db: Session, uid: int) -> list[str]:
    """Les genres les plus regardés, pour un profil."""
    series, films = _titres_vus(uid, "tout", None)
    return [l.libelle for l in db.execute(
        _requete_genres(series, films, NB_GENRES_PROFIL))]


def minutes_totales(db: Session, uid: int) -> int:
    """Tout le temps passé devant ses séries et ses films, depuis le début."""
    series, films = _titres_vus(uid, "tout", None)
    return db.scalar(select(
        select(func.coalesce(func.sum(series.c.minutes), 0)).scalar_subquery()
        + select(func.coalesce(func.sum(films.c.minutes), 0)).scalar_subquery()))


def detail(db: Session, uid: int, periode: str, type_: str) -> StatsDetail:
    aujourdhui = _aujourdhui()
    debut, debut_avant, fin_avant = _bornes(periode, aujourdhui)
    debut_calendrier = aujourdhui - timedelta(days=7 * SEMAINES_CALENDRIER - 1)
    jours = _jours(db, uid, type_, debut_calendrier)

    choisis = {j: v for j, v in jours.items() if debut is None or j >= debut}
    episodes = sum(v.episodes for v in choisis.values())
    minutes = sum(v.minutes for v in choisis.values())
    rattrapes = sum(v.rattrapes for v in choisis.values())
    if debut is None:
        # sur tout l'historique, un épisode rattrapé reste un épisode vu
        episodes += rattrapes
        minutes += sum(v.minutes_rattrapees for v in choisis.values())

    series_vues, films_vus = _titres_vus(uid, type_, debut)
    nb_series, titres = _titres(db, series_vues, films_vus)
    return StatsDetail(
        minutes=minutes,
        minutes_precedentes=None if debut is None else sum(
            v.minutes for j, v in jours.items() if debut_avant <= j <= fin_avant),
        episodes=episodes,
        films=len(set().union(*(v.ids_films for v in choisis.values()))),
        series=nb_series,
        episodes_rattrapes=rattrapes,
        titres=titres,
        calendrier=_calendrier(jours, debut_calendrier),
        genres=_genres(db, series_vues, films_vus, minutes),
        acteurs=_acteurs(db, series_vues, films_vus))
