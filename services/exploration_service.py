# services/exploration_service.py — rangées d'exploration de l'accueil :
# genres, plateformes, mieux notés, bientôt en salles, suggestions perso.
#
# Les listes TMDB sont paginées par 20. Une rangée qui mêle séries et films lit
# la même page des deux côtés et les entrelace : 40 titres par page.
import asyncio
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from models import Film, Serie, SuivreFilm, SuivreSerie, VisionnerFilm
from schemas.recherche import ResultatRecherche
from services.tmdb_client import ClientTMDB

TypeTitre = Literal["serie", "film"]

# Plateformes de streaming en France : identifiants TMDB (données JustWatch),
# relevés sur /watch/providers?watch_region=FR le 17/12/2026.
PLATEFORMES = {
    "netflix": 8,
    "prime": 119,
    "disney": 337,
    "canal": 381,
    "apple": 350,
}
Plateforme = Literal["netflix", "prime", "disney", "canal", "apple"]

# Genres proposés en puces sur l'accueil. TMDB n'a pas les mêmes genres pour
# les séries et les films : chaque clé donne les siens de chaque côté (« | »
# veut dire « ou »), ou None quand le genre n'existe que d'un côté.
GENRES: dict[str, tuple[str | None, str | None]] = {
    "action": ("10759", "28|12"),
    "comedie": ("35", "35"),
    "drame": ("18", "18"),
    "crime": ("80", "80"),
    "science_fiction": ("10765", "878|14"),
    "horreur": (None, "27"),
    "thriller": ("9648", "53|9648"),
    "romance": (None, "10749"),
    "animation": ("16", "16"),
    "documentaire": ("99", "99"),
    "famille": ("10751|10762", "10751"),
}
Genre = Literal["action", "comedie", "drame", "crime", "science_fiction", "horreur",
                "thriller", "romance", "animation", "documentaire", "famille"]

# Sans plancher de votes, le tri par popularité remonte des titres que
# personne n'a notés (doublons, fiches vides).
VOTES_MINIMUM = 20
# Les nouveautés ont peu de votes : un plancher plus bas, qui écarte quand même
# les fiches vides.
VOTES_MINIMUM_RECENTS = 10
# « Mieux notés » : il faut beaucoup de votes pour qu'une moyenne veuille dire
# quelque chose (les films en reçoivent bien plus que les séries).
VOTES_MIEUX_NOTES_SERIES = 500
VOTES_MIEUX_NOTES_FILMS = 2000

# « Récent » sur une plateforme : TMDB ne dit pas quand un titre y est arrivé.
# On prend les séries lancées et les films sortis dans l'année, triés par
# popularité. Filtrer les séries sur leurs épisodes récents remontait les
# séries interminables (catch, talk-shows) au lieu des nouveautés.
FENETRE_RECENTE = timedelta(days=365)

# Suggestions : au plus tant de titres de départ, et de suggestions renvoyées.
GRAINES_MAX = 6
SUGGESTIONS_MAX = 20


def _projeter(donnees: dict | None, type_: TypeTitre) -> list[ResultatRecherche]:
    return [ResultatRecherche.depuis_tmdb(brut, type_)
            for brut in (donnees or {}).get("results", [])]


def entrelacer(*listes: list[ResultatRecherche]) -> list[ResultatRecherche]:
    """Un titre de chaque liste à tour de rôle, sans doublon : une rangée
    mixte alterne séries et films au lieu de les empiler."""
    vus: set[tuple[str, int]] = set()
    resultat = []
    for rang in range(max((len(l) for l in listes), default=0)):
        for liste in listes:
            if rang < len(liste):
                titre = liste[rang]
                cle = (titre.type, titre.reference_tmdb)
                if cle not in vus:
                    vus.add(cle)
                    resultat.append(titre)
    return resultat


async def mieux_notes(tmdb: ClientTMDB, page: int) -> list[ResultatRecherche]:
    """Les mieux notés, avec un plancher de votes : la liste « top rated » de
    TMDB remontait des titres pas encore diffusés ou notés par une poignée de
    gens."""
    tri = {"sort_by": "vote_average.desc"}
    series, films = await asyncio.gather(
        tmdb.decouvrir("tv", page, **tri, **{"vote_count.gte": VOTES_MIEUX_NOTES_SERIES}),
        tmdb.decouvrir("movie", page, **tri, **{"vote_count.gte": VOTES_MIEUX_NOTES_FILMS}))
    return entrelacer(_projeter(series, "serie"), _projeter(films, "film"))


async def bientot_en_salles(tmdb: ClientTMDB, page: int,
                            aujourdhui: date) -> list[ResultatRecherche]:
    """Films à venir. TMDB y laisse des films déjà sortis depuis quelques
    jours : on ne garde que ceux dont la sortie est encore devant nous."""
    films = _projeter(await tmdb.prochainement(page), "film")
    return [f for f in films if f.date_sortie is None or f.date_sortie > aujourdhui]


async def par_genre(tmdb: ClientTMDB, genre: str, page: int) -> list[ResultatRecherche]:
    genres_series, genres_films = GENRES[genre]
    communs = {"sort_by": "popularity.desc", "vote_count.gte": VOTES_MINIMUM}
    series, films = await asyncio.gather(
        tmdb.decouvrir("tv", page, with_genres=genres_series, **communs)
        if genres_series else _rien(),
        tmdb.decouvrir("movie", page, with_genres=genres_films, **communs)
        if genres_films else _rien())
    return entrelacer(_projeter(series, "serie"), _projeter(films, "film"))


async def par_plateforme(tmdb: ClientTMDB, plateforme: str, page: int,
                         aujourdhui: date) -> list[ResultatRecherche]:
    communs = {"sort_by": "popularity.desc", "watch_region": "FR",
               "with_watch_providers": PLATEFORMES[plateforme],
               "with_watch_monetization_types": "flatrate",
               # écarte les fiches à peine renseignées (titres non traduits…)
               "vote_count.gte": VOTES_MINIMUM_RECENTS}
    series, films = await asyncio.gather(
        tmdb.decouvrir("tv", page, **communs,
                       **{"first_air_date.gte": (aujourdhui - FENETRE_RECENTE).isoformat()}),
        tmdb.decouvrir("movie", page, **communs,
                       **{"primary_release_date.gte":
                          (aujourdhui - FENETRE_RECENTE).isoformat()}))
    return entrelacer(_projeter(series, "serie"), _projeter(films, "film"))


async def _rien() -> None:
    return None


# --- suggestions personnelles ------------------------------------------------

def graines_et_exclusions(db: Session, id_utilisateur: int
                          ) -> tuple[list[tuple[TypeTitre, int]], set[tuple[str, int]]]:
    """Les titres dont partir, et ceux à ne jamais suggérer.

    Graines, dans l'ordre : favoris, puis séries en cours ajoutées en dernier,
    puis derniers films vus. Exclus : tout ce que l'utilisateur suit, a mis de
    côté ou a vu — on ne suggère pas ce qu'il connaît déjà.
    Deux requêtes, quel que soit le nombre de titres.
    """
    series = db.execute(
        select(Serie.reference_tmdb, SuivreSerie.favori, SuivreSerie.statut_suivi)
        .join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
        .where(SuivreSerie.id_utilisateur == id_utilisateur)
        .order_by(SuivreSerie.date_ajout.desc())).all()
    dernier_vu = (select(VisionnerFilm.id_film,
                         func.max(VisionnerFilm.date_visionnage).label("quand"))
                  .where(VisionnerFilm.id_utilisateur == id_utilisateur)
                  .group_by(VisionnerFilm.id_film).subquery())
    suivi = (select(SuivreFilm.id_film, SuivreFilm.favori)
             .where(SuivreFilm.id_utilisateur == id_utilisateur).subquery())
    films = db.execute(
        select(Film.reference_tmdb,
               func.coalesce(suivi.c.favori, False).label("favori"),
               dernier_vu.c.quand)
        .outerjoin(suivi, suivi.c.id_film == Film.id_film)
        .outerjoin(dernier_vu, dernier_vu.c.id_film == Film.id_film)
        .where(or_(suivi.c.id_film.is_not(None), dernier_vu.c.id_film.is_not(None)))
        .order_by(dernier_vu.c.quand.desc().nulls_last())).all()

    exclus = ({("serie", s.reference_tmdb) for s in series}
              | {("film", f.reference_tmdb) for f in films})
    graines: list[tuple[TypeTitre, int]] = []
    candidats = (
        [("serie", s.reference_tmdb) for s in series if s.favori]
        + [("film", f.reference_tmdb) for f in films if f.favori]
        + [("serie", s.reference_tmdb) for s in series if s.statut_suivi == "en_cours"]
        + [("film", f.reference_tmdb) for f in films if f.quand is not None])
    for graine in candidats:
        if graine not in graines:
            graines.append(graine)
        if len(graines) == GRAINES_MAX:
            break
    return graines, exclus


def classer_suggestions(recommandations: list[list[ResultatRecherche]],
                        exclus: set[tuple[str, int]]) -> list[ResultatRecherche]:
    """Fusionne les recommandations de chaque graine. Un titre recommandé à
    partir de plusieurs graines passe devant ; à égalité, l'ordre des graines
    puis le rang dans leur liste départagent."""
    scores: dict[tuple[str, int], list] = {}
    for rang_graine, liste in enumerate(recommandations):
        for rang, titre in enumerate(liste):
            cle = (titre.type, titre.reference_tmdb)
            if cle in exclus:
                continue
            if cle not in scores:
                scores[cle] = [0, (rang_graine, rang), titre]
            scores[cle][0] += 1
    classes = sorted(scores.values(), key=lambda s: (-s[0], s[1]))
    return [titre for _, _, titre in classes[:SUGGESTIONS_MAX]]
