# api/collection.py — collections : listes de séries et de films des utilisateurs.
#
# Toutes les routes sont synchrones : aucune n'attend TMDB. Un titre ajouté vient
# d'une fiche que l'app a ouverte, donc déjà en cache (GET /series ou /films).
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.communs import film_par_reference, serie_par_reference
from api.dependances import utilisateur_courant
from core.moderation_texte import contient_propos_interdits
from db.database import get_db
from models import Collection, ElementCollection, LikeCollection, Notification, Utilisateur
from schemas.collection import (CollectionCreation, CollectionDetail, CollectionMaj,
                                CollectionResume, ElementAjout, OrdreElements)
from services import collection_service, notification_service, partage_service

router = APIRouter()

INTROUVABLE = "Collection introuvable."


def _refuser_propos_interdits(*textes: str | None) -> None:
    """Même filtre que les avis (App Store 1.2) : refus à la publication."""
    if any(contient_propos_interdits(texte) for texte in textes):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Ce texte contient des mots qu'on n'accepte pas ici.")


def _la_mienne(db: Session, id_collection: int, utilisateur: Utilisateur) -> Collection:
    """Ma collection, ou 404 : celle d'un autre ne se modifie pas, et on ne
    révèle pas qu'elle existe."""
    collection = db.get(Collection, id_collection)
    if collection is None or collection.id_utilisateur != utilisateur.id_utilisateur:
        raise HTTPException(status.HTTP_404_NOT_FOUND, INTROUVABLE)
    return collection


def _visible(db: Session, id_collection: int, utilisateur: Utilisateur) -> Collection:
    collection = collection_service.visible(db, id_collection, utilisateur.id_utilisateur)
    if collection is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, INTROUVABLE)
    return collection


def _detail(db: Session, collection: Collection, utilisateur: Utilisateur) -> CollectionDetail:
    resume = collection_service.resumer(db, [collection], utilisateur.id_utilisateur)[0]
    return CollectionDetail(
        **resume.model_dump(),
        elements=collection_service.elements(db, collection.id_collection),
        lien=(partage_service.lien_collection(collection.id_collection)
              if collection.est_publique else None))


@router.post("/collections", response_model=CollectionDetail,
             status_code=status.HTTP_201_CREATED)
def creer_collection(
    donnees: CollectionCreation,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    _refuser_propos_interdits(donnees.nom, donnees.description)
    nombre = db.scalar(select(func.count()).select_from(Collection).where(
        Collection.id_utilisateur == utilisateur.id_utilisateur)) or 0
    if nombre >= collection_service.MAX_COLLECTIONS:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Tu as atteint la limite de {collection_service.MAX_COLLECTIONS} collections.")
    collection = Collection(id_utilisateur=utilisateur.id_utilisateur,
                            **donnees.model_dump())
    db.add(collection)
    db.commit()
    db.refresh(collection)
    return _detail(db, collection, utilisateur)


@router.get("/collections/moi", response_model=list[CollectionResume])
def mes_collections(
    type: Literal["serie", "film"] | None = None,
    reference_tmdb: int | None = None,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Mes collections, la dernière modifiée d'abord.

    Avec `type` et `reference_tmdb`, chaque carte dit si la collection contient
    déjà ce titre : c'est la fenêtre « Ajouter à une collection » d'une fiche.
    """
    if (type is None) != (reference_tmdb is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "type et reference_tmdb vont ensemble.")
    # titre absent du cache (-1) : aucune collection ne peut le contenir
    contient = None
    if type == "serie" and reference_tmdb is not None:
        serie = serie_par_reference(db, reference_tmdb)
        contient = ("serie", serie.id_serie if serie else -1)
    elif type == "film" and reference_tmdb is not None:
        film = film_par_reference(db, reference_tmdb)
        contient = ("film", film.id_film if film else -1)
    collections = list(db.scalars(select(Collection).where(
        Collection.id_utilisateur == utilisateur.id_utilisateur)
        .order_by(Collection.date_modification.desc(), Collection.id_collection.desc())))
    return collection_service.resumer(db, collections, utilisateur.id_utilisateur, contient)


@router.get("/collections/populaires", response_model=list[CollectionResume])
def collections_populaires(
    limite: int = Query(20, ge=1, le=50),
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les collections publiques des autres les plus likées (non vides)."""
    likes = (select(LikeCollection.id_collection, func.count().label("nombre"))
             .group_by(LikeCollection.id_collection).subquery())
    non_vides = select(ElementCollection.id_collection)
    collections = list(db.scalars(
        select(Collection)
        .outerjoin(likes, likes.c.id_collection == Collection.id_collection)
        .where(collection_service.visibles_pour(db, utilisateur.id_utilisateur),
               Collection.id_utilisateur != utilisateur.id_utilisateur,
               Collection.id_collection.in_(non_vides))
        .order_by(func.coalesce(likes.c.nombre, 0).desc(),
                  Collection.date_modification.desc())
        .limit(limite)))
    return collection_service.resumer(db, collections, utilisateur.id_utilisateur)


@router.get("/collections/aimees", response_model=list[CollectionResume])
def collections_aimees(
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les collections que j'aime, le dernier like d'abord. Une collection
    redevenue privée, ou dont l'auteur est bloqué, n'y figure plus."""
    collections = list(db.scalars(
        select(Collection)
        .join(LikeCollection, LikeCollection.id_collection == Collection.id_collection)
        .where(LikeCollection.id_utilisateur == utilisateur.id_utilisateur,
               collection_service.visibles_pour(db, utilisateur.id_utilisateur))
        .order_by(LikeCollection.date_like.desc(), Collection.id_collection.desc())))
    return collection_service.resumer(db, collections, utilisateur.id_utilisateur)


@router.get("/utilisateurs/{id_utilisateur}/collections",
            response_model=list[CollectionResume])
def collections_de(
    id_utilisateur: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Les collections d'une personne que je peux voir : ses publiques (toutes
    si c'est moi). Personne bloquée ou suspendue : liste vide, comme si elle
    n'en avait pas."""
    collections = list(db.scalars(select(Collection).where(
        Collection.id_utilisateur == id_utilisateur,
        collection_service.visibles_pour(db, utilisateur.id_utilisateur))
        .order_by(Collection.date_modification.desc(), Collection.id_collection.desc())))
    return collection_service.resumer(db, collections, utilisateur.id_utilisateur)


@router.get("/collections/{id_collection}", response_model=CollectionDetail)
def detail_collection(
    id_collection: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    return _detail(db, _visible(db, id_collection, utilisateur), utilisateur)


@router.patch("/collections/{id_collection}", response_model=CollectionDetail)
def modifier_collection(
    id_collection: int,
    donnees: CollectionMaj,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    collection = _la_mienne(db, id_collection, utilisateur)
    champs = donnees.model_dump(exclude_unset=True)
    if champs.get("nom", ...) is None or champs.get("est_publique", ...) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "nom et est_publique ne peuvent pas être effacés.")
    _refuser_propos_interdits(champs.get("nom"), champs.get("description"))
    for champ, valeur in champs.items():
        setattr(collection, champ, valeur)
    collection_service.toucher(collection)
    db.commit()
    db.refresh(collection)
    return _detail(db, collection, utilisateur)


@router.delete("/collections/{id_collection}", status_code=status.HTTP_204_NO_CONTENT)
def supprimer_collection(
    id_collection: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    db.delete(_la_mienne(db, id_collection, utilisateur))
    db.commit()


@router.post("/collections/{id_collection}/elements", response_model=CollectionDetail,
             status_code=status.HTTP_201_CREATED)
def ajouter_element(
    id_collection: int,
    donnees: ElementAjout,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    collection = _la_mienne(db, id_collection, utilisateur)
    if donnees.type == "serie":
        titre = serie_par_reference(db, donnees.reference_tmdb)
        cible = {"id_serie": titre.id_serie} if titre else None
    else:
        titre = film_par_reference(db, donnees.reference_tmdb)
        cible = {"id_film": titre.id_film} if titre else None
    if cible is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Titre introuvable.")

    nombre = db.scalar(select(func.count()).select_from(ElementCollection).where(
        ElementCollection.id_collection == id_collection)) or 0
    if nombre >= collection_service.MAX_ELEMENTS:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Une collection ne peut pas dépasser {collection_service.MAX_ELEMENTS} titres.")

    db.add(ElementCollection(
        id_collection=id_collection,
        position=collection_service.prochaine_position(db, id_collection), **cible))
    collection_service.toucher(collection)
    try:
        db.commit()
    except IntegrityError:
        # uq_element_serie / uq_element_film : déjà dans la collection
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Ce titre est déjà dans la collection.")
    db.refresh(collection)
    return _detail(db, collection, utilisateur)


@router.delete("/collections/{id_collection}/elements/{id_element}",
               status_code=status.HTTP_204_NO_CONTENT)
def retirer_element(
    id_collection: int,
    id_element: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    collection = _la_mienne(db, id_collection, utilisateur)
    element = db.scalar(select(ElementCollection).where(
        ElementCollection.id_element == id_element,
        ElementCollection.id_collection == id_collection))
    if element is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Élément introuvable.")
    db.delete(element)
    collection_service.toucher(collection)
    db.commit()


@router.put("/collections/{id_collection}/ordre", response_model=CollectionDetail)
def ordonner_elements(
    id_collection: int,
    donnees: OrdreElements,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Réordonne la collection. La liste doit contenir exactement ses éléments :
    un ordre partiel laisserait des positions en double ou des trous."""
    collection = _la_mienne(db, id_collection, utilisateur)
    elements = {e.id_element: e for e in db.scalars(select(ElementCollection).where(
        ElementCollection.id_collection == id_collection))}
    if sorted(donnees.ids_elements) != sorted(elements):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "L'ordre doit contenir chaque élément une fois.")
    for position, id_element in enumerate(donnees.ids_elements, start=1):
        elements[id_element].position = position
    collection_service.toucher(collection)
    db.commit()
    db.refresh(collection)
    return _detail(db, collection, utilisateur)


@router.post("/collections/{id_collection}/like", status_code=status.HTTP_204_NO_CONTENT)
def liker(
    id_collection: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Idempotent : liker deux fois ne compte qu'une fois.

    L'auteur est prévenu du premier like de chaque personne seulement : retirer
    puis remettre son like ne le notifie pas une seconde fois.
    """
    collection = _visible(db, id_collection, utilisateur)
    if collection.id_utilisateur == utilisateur.id_utilisateur:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Tu ne peux pas liker ta propre collection.")
    # une seule requête, et deux likes simultanés (double tap) ne se heurtent
    # plus sur la clé primaire : le second ne fait rien
    nouveau = db.scalar(insert(LikeCollection).values(
        id_utilisateur=utilisateur.id_utilisateur, id_collection=id_collection)
        .on_conflict_do_nothing().returning(LikeCollection.id_collection))
    if nouveau is None:
        return
    deja_notifie = db.scalar(select(Notification.id_notification).where(
        Notification.type == "like_collection",
        Notification.id_collection == id_collection,
        Notification.id_acteur == utilisateur.id_utilisateur).limit(1))
    if deja_notifie is not None:
        db.commit()
        return
    # notifier valide le like avec la notification : un seul commit
    notification_service.notifier(
        db, collection.id_utilisateur, "like_collection",
        f"{utilisateur.pseudo} a aimé ta collection « {collection.nom} »",
        id_acteur=utilisateur.id_utilisateur, id_collection=id_collection,
        donnees={"cible": "collection", "id_collection": str(id_collection),
                 "id_acteur": str(utilisateur.id_utilisateur)})


@router.delete("/collections/{id_collection}/like", status_code=status.HTTP_204_NO_CONTENT)
def ne_plus_liker(
    id_collection: int,
    utilisateur: Utilisateur = Depends(utilisateur_courant),
    db: Session = Depends(get_db),
):
    """Toujours possible, même si la collection est devenue invisible : retirer
    son like ne révèle rien."""
    db.execute(delete(LikeCollection).where(
        LikeCollection.id_utilisateur == utilisateur.id_utilisateur,
        LikeCollection.id_collection == id_collection))
    db.commit()
