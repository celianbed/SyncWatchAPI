# services/profil_service.py — ce qu'un profil met en avant : titres épinglés et
# genres favoris. Sert au profil dans l'app et à sa page web partagée.
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from models import (Film, Serie, SuivreFilm, SuivreSerie, TitreEpingle,
                    Utilisateur, VisionnerFilm)
from schemas.profil import Epingles, Vitrine
from schemas.recherche import ResultatRecherche
from services import stats_service

# Une bibliothèque entière tient dans la fenêtre de choix, qui la filtre sur place.
MAX_EPINGLABLES = 1000


def epingles(db: Session, uid: int) -> Epingles:
    """Les titres épinglés d'une personne, dans son ordre, en une requête."""
    lignes = db.execute(
        select(Serie, Film)
        .select_from(TitreEpingle)
        .outerjoin(Serie, Serie.id_serie == TitreEpingle.id_serie)
        .outerjoin(Film, Film.id_film == TitreEpingle.id_film)
        .where(TitreEpingle.id_utilisateur == uid)
        .order_by(TitreEpingle.rang)).all()
    return Epingles(
        series=[ResultatRecherche.depuis_serie(s) for s, _ in lignes if s is not None],
        films=[ResultatRecherche.depuis_film(f) for _, f in lignes if f is not None])


def vitrine(db: Session, uid: int, *, avec_temps: bool = False) -> Vitrine:
    """Le haut d'un profil. Le temps passé n'est donné qu'à la personne elle-même,
    pour son image de story : les autres voient ses goûts, pas ses heures."""
    return Vitrine(
        minutes=stats_service.minutes_totales(db, uid) if avec_temps else None,
        genres=stats_service.genres_favoris(db, uid),
        epingles=epingles(db, uid))


def _ids(db: Session, modele, cle, references: list[int]) -> list[int] | None:
    """Les ids internes, dans l'ordre demandé. None si une référence est absente
    du cache : l'app n'épingle que des titres de la bibliothèque, donc connus."""
    if not references:
        return []
    connus = dict(db.execute(select(modele.reference_tmdb, cle).where(
        modele.reference_tmdb.in_(references))).tuples().all())
    if len(connus) != len(references):
        return None
    return [connus[r] for r in references]


def epingler(db: Session, uid: int, series: list[int], films: list[int]) -> bool:
    """Remplace tous les titres épinglés. False si un titre est inconnu : rien
    n'est alors changé."""
    ids_series = _ids(db, Serie, Serie.id_serie, series)
    ids_films = _ids(db, Film, Film.id_film, films)
    if ids_series is None or ids_films is None:
        return False
    # Deux enregistrements simultanés (double tap) effaceraient tous les deux
    # puis inséreraient les mêmes rangs : le second attend ici le premier.
    db.execute(select(Utilisateur.id_utilisateur)
               .where(Utilisateur.id_utilisateur == uid).with_for_update())
    db.execute(delete(TitreEpingle).where(TitreEpingle.id_utilisateur == uid))
    db.add_all(
        [TitreEpingle(id_utilisateur=uid, type="serie", rang=rang, id_serie=i)
         for rang, i in enumerate(ids_series, start=1)]
        + [TitreEpingle(id_utilisateur=uid, type="film", rang=rang, id_film=i)
           for rang, i in enumerate(ids_films, start=1)])
    db.commit()
    return True


def epinglables(db: Session, uid: int, type_: str) -> list[ResultatRecherche]:
    """Ma bibliothèque, pour choisir quoi épingler : les favoris d'abord, puis
    le reste par ordre alphabétique."""
    if type_ == "serie":
        return [ResultatRecherche.depuis_serie(s) for s in db.scalars(
            select(Serie).join(SuivreSerie, SuivreSerie.id_serie == Serie.id_serie)
            .where(SuivreSerie.id_utilisateur == uid)
            .order_by(SuivreSerie.favori.desc(), Serie.titre).limit(MAX_EPINGLABLES))]
    vus = select(VisionnerFilm.id_film).where(VisionnerFilm.id_utilisateur == uid)
    return [ResultatRecherche.depuis_film(f) for f in db.scalars(
        select(Film)
        .outerjoin(SuivreFilm, (SuivreFilm.id_film == Film.id_film)
                   & (SuivreFilm.id_utilisateur == uid))
        # un film seulement « à voir » n'est pas encore un préféré
        .where(or_(SuivreFilm.favori.is_(True), Film.id_film.in_(vus)))
        .order_by(SuivreFilm.favori.desc().nulls_last(), Film.titre)
        .limit(MAX_EPINGLABLES))]
