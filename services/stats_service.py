# services/stats_service.py — l'écran Statistiques : totaux, activité, goûts.
#
# Une requête SQL coûte environ 140 ms en prod : l'activité est donc lue en une
# fois, agrégée par jour, et tout ce qui en découle (totaux, comparaison,
# barres, calendrier, jours d'affilée) se calcule ici, en Python.
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import (ARRAY, Integer, case, cast, func, literal, null, select,
                        union_all)
from sqlalchemy.orm import Session

from models import (Acteur, Avis, CastingFilm, CastingSerie, Episode, Film,
                    Genre, Saison, Serie, SuivreSerie, VisionnerEpisode,
                    VisionnerFilm, categoriser_film, categoriser_serie)
from schemas.stats import (ActeurRegarde, BarreActivite, GenreRegarde,
                           JourActif, Rythme, StatsDetail, StatsNotes,
                           TitreRegarde)
from services.notification_service import FUSEAU_UTILISATEURS

# « J'en suis là » et « saison vue » datent tous leurs épisodes du même instant
# (now() est figé dans une transaction). Au-delà de ce nombre, ce n'est pas une
# soirée devant l'écran mais un rattrapage de l'historique. En dessous, on garde :
# regarder trois épisodes puis tout cocher d'un geste est un vrai visionnage.
SEUIL_RATTRAPAGE = 6

SEMAINES_CALENDRIER = 26
MAX_MOIS = 24          # au-delà, « tout » passe en barres annuelles
MIN_MOIS = 6           # en deçà, une barre seule ne dirait rien
MIN_COMPARABLES = 3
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


def _jours(db: Session, uid: int, type_: str) -> dict[date, _Jour]:
    """L'activité jour par jour, à l'heure de Paris : tout l'historique, une requête."""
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
                   cast(null(), ARRAY(Integer)).label("ids"))
            .join(Episode, Episode.id_episode == vus.c.id_episode)
            .group_by(jour))
    if type_ != "serie":
        jour = jour_paris(VisionnerFilm.date_visionnage)
        requetes.append(
            select(jour.label("jour"), literal(True).label("est_film"),
                   func.count().label("n"),
                   func.coalesce(func.sum(Film.duree), 0).label("minutes"),
                   literal(0).label("n_rattrapes"),
                   literal(0).label("minutes_rattrapees"),
                   func.array_agg(VisionnerFilm.id_film).label("ids"))
            .join(Film, Film.id_film == VisionnerFilm.id_film)
            .where(VisionnerFilm.id_utilisateur == uid)
            .group_by(jour))

    jours: dict[date, _Jour] = defaultdict(_Jour)
    for ligne in db.execute(union_all(*requetes)):
        j = jours[ligne.jour]
        if ligne.est_film:
            j.films, j.minutes_films = ligne.n, ligne.minutes
            j.ids_films = set(ligne.ids)
        else:
            j.episodes, j.minutes_episodes = ligne.n, ligne.minutes
            j.rattrapes, j.minutes_rattrapees = (ligne.n_rattrapes,
                                                 ligne.minutes_rattrapees)
    return dict(jours)


def _barres(jours: dict[date, _Jour], periode: str, debut: date | None,
            aujourdhui: date) -> tuple[str, list[BarreActivite]]:
    """Le graphique d'activité, trous compris : un jour sans rien est une barre à 0."""
    if periode in ("7j", "30j"):
        unite, cle = "jour", lambda j: j
        debuts = [debut + timedelta(days=i) for i in range((aujourdhui - debut).days + 1)]
    else:
        ce_mois = aujourdhui.replace(day=1)
        if periode == "12m":
            premier = debut
        else:
            actifs = [j for j, v in jours.items() if v.visionnages]
            if not actifs:
                return "mois", []
            premier = min(min(actifs).replace(day=1), _plus_mois(ce_mois, 1 - MIN_MOIS))
        nb_mois = (ce_mois.year - premier.year) * 12 + ce_mois.month - premier.month + 1
        if nb_mois <= MAX_MOIS:
            unite, cle = "mois", lambda j: j.replace(day=1)
            debuts = [_plus_mois(premier, i) for i in range(nb_mois)]
        else:
            unite, cle = "annee", lambda j: date(j.year, 1, 1)
            debuts = [date(a, 1, 1) for a in range(premier.year, aujourdhui.year + 1)]

    sommes = {d: [0, 0, 0] for d in debuts}
    for jour, v in jours.items():
        if (somme := sommes.get(cle(jour))) is not None:
            somme[0] += v.episodes
            somme[1] += v.films
            somme[2] += v.minutes
    return unite, [BarreActivite(debut=d, episodes=e, films=f, minutes=m)
                   for d, (e, f, m) in sommes.items()]


def _rythme(jours: dict[date, _Jour], aujourdhui: date) -> Rythme:
    actifs = sorted(j for j, v in jours.items() if v.visionnages)
    record = suite = 0
    precedent = None
    for jour in actifs:
        suite = suite + 1 if precedent and (jour - precedent).days == 1 else 1
        record = max(record, suite)
        precedent = jour
    # la série tient encore si on n'a simplement pas (encore) regardé aujourd'hui
    en_cours = suite if precedent and (aujourdhui - precedent).days <= 1 else 0

    def en_jour(jour: date) -> JourActif:
        return JourActif(jour=jour, visionnages=jours[jour].visionnages,
                         minutes=jours[jour].minutes)

    limite = aujourdhui - timedelta(weeks=SEMAINES_CALENDRIER)
    meilleur = max(actifs, key=lambda j: (jours[j].minutes, j), default=None)
    return Rythme(
        jours_consecutifs=en_cours, record_consecutifs=record,
        meilleur_jour=en_jour(meilleur) if meilleur else None,
        calendrier=[en_jour(j) for j in actifs if j > limite])


def _jour_prefere(jours: dict[date, _Jour]) -> int | None:
    minutes = [0] * 7
    for jour, v in jours.items():
        minutes[jour.weekday()] += v.minutes
    return minutes.index(max(minutes)) + 1 if any(minutes) else None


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


def _genres(db: Session, series, films, minutes_totales: int,
            limite: int = NB_GENRES) -> list[GenreRegarde]:
    parties = []
    if series is not None:
        parties.append(select(categoriser_serie.c.id_genre, series.c.minutes)
                       .join(series, series.c.id_serie == categoriser_serie.c.id_serie))
    if films is not None:
        parties.append(select(categoriser_film.c.id_genre, films.c.minutes)
                       .join(films, films.c.id_film == categoriser_film.c.id_film))
    t = union_all(*parties).subquery()
    minutes = func.sum(t.c.minutes)
    lignes = db.execute(
        select(Genre.id_genre, Genre.libelle, minutes.label("minutes"))
        .join(t, t.c.id_genre == Genre.id_genre)
        .group_by(Genre.id_genre).having(minutes > 0)
        .order_by(minutes.desc(), Genre.libelle).limit(limite))
    return [GenreRegarde(id_genre=l.id_genre, libelle=l.libelle, minutes=l.minutes,
                         part=round(100 * l.minutes / minutes_totales))
            for l in lignes]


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


def _notes(db: Session, uid: int, type_: str, debut: date | None) -> StatsNotes:
    # une note d'épisode compte dans la répartition, mais n'a pas d'équivalent TMDB
    note_tmdb = func.nullif(func.coalesce(Serie.note_moyenne_tmdb,
                                          Film.note_moyenne_tmdb), 0)
    requete = (
        select(Avis.note, func.count().label("n"),
               func.count(note_tmdb).label("comparables"),
               func.coalesce(func.sum(Avis.note - note_tmdb), 0).label("ecart"))
        .outerjoin(Serie, Serie.id_serie == Avis.id_serie)
        .outerjoin(Film, Film.id_film == Avis.id_film)
        .where(Avis.id_utilisateur == uid, Avis.note.is_not(None))
        .group_by(Avis.note))
    if type_ == "film":
        requete = requete.where(Avis.id_film.is_not(None))
    elif type_ == "serie":
        requete = requete.where(Avis.id_film.is_(None))
    if debut is not None:
        requete = requete.where(Avis.date_creation >= _minuit(debut))

    repartition, comparables, ecart = [0] * 10, 0, 0.0
    for ligne in db.execute(requete):
        repartition[ligne.note - 1] = ligne.n
        comparables += ligne.comparables
        ecart += float(ligne.ecart)
    total = sum(repartition)
    somme = sum(note * n for note, n in enumerate(repartition, start=1))
    return StatsNotes(
        repartition=repartition, total=total,
        moyenne=round(somme / total, 1) if total else None,
        ecart_tmdb=(round(ecart / comparables, 1)
                    if comparables >= MIN_COMPARABLES else None))


def _statuts(db: Session, uid: int) -> dict[str, int]:
    return dict(db.execute(
        select(SuivreSerie.statut_suivi, func.count())
        .where(SuivreSerie.id_utilisateur == uid)
        .group_by(SuivreSerie.statut_suivi)).tuples().all())


def titres(db: Session, uid: int, periode: str, type_: str,
           id_genre: int | None, id_acteur: int | None) -> list[TitreRegarde]:
    """Les titres derrière un genre ou un acteur des stats, mêmes filtres que
    l'écran : le compte annoncé et la liste ouverte doivent concorder."""
    debut, _, _ = _bornes(periode, _aujourdhui())
    series_vues, films_vus = _titres_vus(uid, type_, debut)
    return _titres(db, series_vues, films_vus, MAX_TITRES_LISTE, id_genre, id_acteur)[1]


def resume(db: Session, uid: int) -> tuple[int, list[GenreRegarde]]:
    """(temps total en minutes, genres les plus regardés) pour un profil."""
    series, films = _titres_vus(uid, "tout", None)
    minutes = db.scalar(select(
        select(func.coalesce(func.sum(series.c.minutes), 0)).scalar_subquery()
        + select(func.coalesce(func.sum(films.c.minutes), 0)).scalar_subquery()))
    if not minutes:
        return 0, []
    return minutes, _genres(db, series, films, minutes, limite=NB_GENRES_PROFIL)


def detail(db: Session, uid: int, periode: str, type_: str) -> StatsDetail:
    aujourdhui = _aujourdhui()
    debut, debut_avant, fin_avant = _bornes(periode, aujourdhui)
    jours = _jours(db, uid, type_)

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
    unite, activite = _barres(jours, periode, debut, aujourdhui)
    return StatsDetail(
        minutes=minutes,
        minutes_precedentes=None if debut is None else sum(
            v.minutes for j, v in jours.items() if debut_avant <= j <= fin_avant),
        episodes=episodes,
        films=len(set().union(*(v.ids_films for v in choisis.values()))),
        series=nb_series,
        episodes_rattrapes=rattrapes,
        unite=unite, activite=activite,
        jour_prefere=_jour_prefere(choisis),
        rythme=_rythme(jours, aujourdhui),
        titres=titres,
        genres=_genres(db, series_vues, films_vus, minutes),
        acteurs=_acteurs(db, series_vues, films_vus),
        notes=_notes(db, uid, type_, debut),
        statuts={} if type_ == "film" else _statuts(db, uid))
