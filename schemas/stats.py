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


class BarreActivite(BaseModel):
    """Une barre du graphique : un jour, un mois ou une année (voir `unite`)."""

    debut: date
    episodes: int
    films: int
    minutes: int


class JourActif(BaseModel):
    jour: date
    visionnages: int
    minutes: int


class Rythme(BaseModel):
    """Régularité, sur tout l'historique : ne dépend pas de la période choisie."""

    jours_consecutifs: int  # série en cours : finit aujourd'hui ou hier
    record_consecutifs: int
    meilleur_jour: JourActif | None
    calendrier: list[JourActif]  # jours actifs des 26 dernières semaines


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


class StatsNotes(BaseModel):
    repartition: list[int]  # 10 valeurs : nombre de notes à 1, à 2… à 10
    total: int
    moyenne: float | None
    # Ta note moins celle de TMDB, en moyenne. Négatif = plus sévère.
    # None sous 3 titres comparables : une seule note n'est pas une tendance.
    ecart_tmdb: float | None


class StatsDetail(BaseModel):
    """L'écran Statistiques en un appel, selon la période et le type choisis."""

    minutes: int
    minutes_precedentes: int | None  # période d'avant, de même durée ; None sur « tout »
    episodes: int
    films: int  # films distincts : un film revu ne compte qu'une fois
    series: int  # séries dont au moins un épisode a été vu
    # Épisodes cochés d'un coup (« J'en suis là », saison entière) : absents des
    # graphiques d'activité, et des totaux dès qu'une période est choisie.
    episodes_rattrapes: int
    unite: Literal["jour", "mois", "annee"]
    activite: list[BarreActivite]
    jour_prefere: int | None  # 1 = lundi … 7 = dimanche
    rythme: Rythme
    titres: list[TitreRegarde]
    genres: list[GenreRegarde]
    acteurs: list[ActeurRegarde]
    notes: StatsNotes
    statuts: dict[str, int]  # {statut de suivi: nombre de séries} ; vide pour les films
