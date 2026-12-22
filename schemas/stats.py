# schemas/stats.py
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel


class StatsGlobales(BaseModel):
    episodes_vus: int
    films_vus: int
    series_suivies: int
    series_terminees: int
    minutes_episodes: int
    minutes_films: int
    minutes_totales: int


class PeriodeStats(BaseModel):
    periode: datetime
    episodes_vus: int
    films_vus: int
    minutes: int  # épisodes + films confondus


PeriodeFiltre = Literal["7j", "30j", "12m", "tout"]
TypeFiltre = Literal["tout", "serie", "film"]


class JourActif(BaseModel):
    """Une case du calendrier d'activité."""

    jour: date
    visionnages: int
    minutes: int
    titres: list[str]  # ce qui a été vu ce jour-là, chaque titre une fois


class TitreRegarde(BaseModel):
    type: Literal["serie", "film"]
    reference_tmdb: int
    titre: str
    affiche: str | None
    minutes: int
    visionnages: int


class GenreRegarde(BaseModel):
    id_genre: int
    libelle: str
    minutes: int
    # Part du temps de visionnage, en %. Un titre a souvent plusieurs genres :
    # le total des parts dépasse donc 100.
    part: int


class ActeurRegarde(BaseModel):
    id_acteur: int
    nom: str
    photo: str | None
    titres: int


class StatsDetail(BaseModel):
    """L'écran Statistiques en un appel, selon la période et le type choisis."""

    minutes: int
    minutes_precedentes: int | None  # période d'avant, de même durée ; None sur « tout »
    episodes: int
    films: int  # films distincts : un film revu ne compte qu'une fois
    series: int  # séries dont au moins un épisode a été vu
    # Épisodes cochés d'un coup (« J'en suis là », saison entière) : absents du
    # calendrier, et des totaux dès qu'une période est choisie.
    episodes_rattrapes: int
    titres: list[TitreRegarde]
    calendrier: list[JourActif]  # jours actifs des 26 dernières semaines, toujours
    genres: list[GenreRegarde]
    acteurs: list[ActeurRegarde]
