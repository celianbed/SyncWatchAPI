# services/collection_service.py — règles de visibilité et cartes des collections.
from collections import Counter, defaultdict

from sqlalchemy import and_, func, or_, select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from models import (Collection, ElementCollection, Film, Genre, LikeCollection,
                    Serie, Signalement, Utilisateur)
from models.film import categoriser_film
from models.serie import categoriser_serie
from schemas.avis import AuteurAvis
from schemas.collection import CollectionResume, ElementPublic
from services import moderation_service

MAX_COLLECTIONS = 50
MAX_ELEMENTS = 200
# collage de couverture : l'app dispose jusqu'à 9 affiches en grille (3×3)
NB_AFFICHES = 9
NB_GENRES = 3


def visibles_pour(db: Session, id_lecteur: int) -> ColumnElement[bool]:
    """Condition SQL : les collections que `id_lecteur` a le droit de voir.

    Les siennes, toutes. Celles des autres seulement si elles sont publiques,
    que l'auteur est actif, qu'aucun blocage ne les sépare (dans un sens ou
    dans l'autre), et que le lecteur ne les a pas signalées : un signalement
    masque aussitôt le contenu pour celui qui l'a fait, comme pour les avis.
    """
    masques = moderation_service.ids_masques(db, id_lecteur)
    signalees = select(Signalement.id_collection).where(
        Signalement.id_signaleur == id_lecteur,
        Signalement.id_collection.is_not(None))
    auteurs_actifs = select(Utilisateur.id_utilisateur).where(
        Utilisateur.statut_compte == "actif")
    return or_(
        Collection.id_utilisateur == id_lecteur,
        and_(Collection.est_publique.is_(True),
             Collection.id_utilisateur.in_(auteurs_actifs),
             Collection.id_utilisateur.not_in(masques),
             Collection.id_collection.not_in(signalees)))


def visible(db: Session, id_collection: int, id_lecteur: int) -> Collection | None:
    return db.scalar(select(Collection).where(
        Collection.id_collection == id_collection, visibles_pour(db, id_lecteur)))


def publiques(db: Session, id_auteur: int, limite: int) -> list[CollectionResume]:
    """Les dernières collections publiques d'une personne, pour sa page web. Une
    collection vide n'a rien à montrer."""
    return resumer(db, list(db.scalars(
        select(Collection)
        .where(Collection.id_utilisateur == id_auteur, Collection.est_publique.is_(True),
               select(ElementCollection.id_element).where(
                   ElementCollection.id_collection == Collection.id_collection).exists())
        .order_by(Collection.date_modification.desc(), Collection.id_collection)
        .limit(limite))), id_auteur)


def resumer(db: Session, collections: list[Collection], id_lecteur: int,
            contient: tuple[str, int] | None = None) -> list[CollectionResume]:
    """Cartes de collections, en un nombre fixe de requêtes quel que soit le lot.

    `contient` = (type, id interne) : indique pour chaque collection si elle
    contient déjà ce titre (fenêtre « Ajouter à une collection »).
    """
    if not collections:
        return []
    ids = [c.id_collection for c in collections]

    auteurs = {u.id_utilisateur: u for u in db.scalars(select(Utilisateur).where(
        Utilisateur.id_utilisateur.in_({c.id_utilisateur for c in collections})))}
    nb_elements = dict(db.execute(
        select(ElementCollection.id_collection, func.count())
        .where(ElementCollection.id_collection.in_(ids))
        .group_by(ElementCollection.id_collection)).all())
    nb_likes = dict(db.execute(
        select(LikeCollection.id_collection, func.count())
        .where(LikeCollection.id_collection.in_(ids))
        .group_by(LikeCollection.id_collection)).all())
    mes_likes = set(db.scalars(select(LikeCollection.id_collection).where(
        LikeCollection.id_utilisateur == id_lecteur,
        LikeCollection.id_collection.in_(ids))))

    # collage : les premières affiches de chaque collection, dans l'ordre
    affiche = func.coalesce(Serie.affiche, Film.affiche)
    rangees = (
        select(ElementCollection.id_collection, affiche.label("affiche"),
               func.row_number().over(partition_by=ElementCollection.id_collection,
                                      order_by=ElementCollection.position).label("rang"))
        .outerjoin(Serie, Serie.id_serie == ElementCollection.id_serie)
        .outerjoin(Film, Film.id_film == ElementCollection.id_film)
        .where(ElementCollection.id_collection.in_(ids), affiche.is_not(None))
        .subquery())
    affiches: dict[int, list[str]] = defaultdict(list)
    for id_collection, chemin in db.execute(
            select(rangees.c.id_collection, rangees.c.affiche)
            .where(rangees.c.rang <= NB_AFFICHES)
            .order_by(rangees.c.id_collection, rangees.c.rang)):
        affiches[id_collection].append(chemin)

    # genres les plus fréquents parmi les titres de la collection
    genres_par_titre = union_all(
        select(ElementCollection.id_collection, Genre.libelle)
        .join(categoriser_serie, categoriser_serie.c.id_serie == ElementCollection.id_serie)
        .join(Genre, Genre.id_genre == categoriser_serie.c.id_genre)
        .where(ElementCollection.id_collection.in_(ids)),
        select(ElementCollection.id_collection, Genre.libelle)
        .join(categoriser_film, categoriser_film.c.id_film == ElementCollection.id_film)
        .join(Genre, Genre.id_genre == categoriser_film.c.id_genre)
        .where(ElementCollection.id_collection.in_(ids))).subquery()
    compteurs: dict[int, Counter] = defaultdict(Counter)
    for id_collection, libelle in db.execute(
            select(genres_par_titre.c.id_collection, genres_par_titre.c.libelle)):
        compteurs[id_collection][libelle] += 1

    contenant: set[int] | None = None
    if contient is not None:
        type_, id_titre = contient
        colonne = (ElementCollection.id_serie if type_ == "serie"
                   else ElementCollection.id_film)
        contenant = set(db.scalars(select(ElementCollection.id_collection).where(
            ElementCollection.id_collection.in_(ids), colonne == id_titre)))

    return [CollectionResume(
        id_collection=c.id_collection, nom=c.nom, description=c.description,
        est_publique=c.est_publique,
        auteur=AuteurAvis.model_validate(auteurs[c.id_utilisateur]),
        nombre_elements=nb_elements.get(c.id_collection, 0),
        nombre_likes=nb_likes.get(c.id_collection, 0),
        je_like=c.id_collection in mes_likes,
        affiches=affiches.get(c.id_collection, []),
        # à égalité, ordre alphabétique : une carte stable d'un appel à l'autre
        genres=[libelle for libelle, _ in sorted(
            compteurs[c.id_collection].items(), key=lambda g: (-g[1], g[0]))][:NB_GENRES],
        date_creation=c.date_creation, date_modification=c.date_modification,
        contient=None if contenant is None else c.id_collection in contenant,
    ) for c in collections]


def elements(db: Session, id_collection: int) -> list[ElementPublic]:
    """Le contenu d'une collection, dans son ordre, en une requête."""
    lignes = db.execute(
        select(ElementCollection.id_element, ElementCollection.position,
               Serie.reference_tmdb.label("ref_serie"), Serie.titre.label("titre_serie"),
               Serie.affiche.label("affiche_serie"),
               Serie.date_premiere_diffusion, Serie.note_moyenne_tmdb.label("note_serie"),
               Film.reference_tmdb.label("ref_film"), Film.titre.label("titre_film"),
               Film.affiche.label("affiche_film"), Film.date_sortie,
               Film.note_moyenne_tmdb.label("note_film"))
        .outerjoin(Serie, Serie.id_serie == ElementCollection.id_serie)
        .outerjoin(Film, Film.id_film == ElementCollection.id_film)
        .where(ElementCollection.id_collection == id_collection)
        .order_by(ElementCollection.position)).all()
    resultat = []
    for l in lignes:
        serie = l.ref_serie is not None
        note = l.note_serie if serie else l.note_film
        resultat.append(ElementPublic(
            id_element=l.id_element, position=l.position,
            type="serie" if serie else "film",
            reference_tmdb=l.ref_serie if serie else l.ref_film,
            titre=l.titre_serie if serie else l.titre_film,
            affiche=l.affiche_serie if serie else l.affiche_film,
            date_sortie=l.date_premiere_diffusion if serie else l.date_sortie,
            note_moyenne=float(note) if note is not None else None))
    return resultat


def toucher(collection: Collection) -> None:
    """Le contenu a changé : la collection remonte en tête de « mes collections ».

    clock_timestamp() et non now() : now() est l'heure du début de la
    transaction, identique pour deux modifications faites dans la même.
    """
    collection.date_modification = func.clock_timestamp()


def prochaine_position(db: Session, id_collection: int) -> int:
    return (db.scalar(select(func.max(ElementCollection.position)).where(
        ElementCollection.id_collection == id_collection)) or 0) + 1

