# schemas/collection.py
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from schemas.avis import AuteurAvis

LONGUEUR_NOM = 80
LONGUEUR_DESCRIPTION = 500


class _TexteCollection(BaseModel):
    @field_validator("nom", "description", mode="before", check_fields=False)
    @classmethod
    def sans_espaces_autour(cls, valeur):
        return valeur.strip() if isinstance(valeur, str) else valeur


class CollectionCreation(_TexteCollection):
    nom: str = Field(min_length=1, max_length=LONGUEUR_NOM)
    description: str | None = Field(default=None, max_length=LONGUEUR_DESCRIPTION)
    est_publique: bool = False


class CollectionMaj(_TexteCollection):
    """PATCH : seuls les champs fournis changent ; description à null l'efface."""

    nom: str | None = Field(default=None, min_length=1, max_length=LONGUEUR_NOM)
    description: str | None = Field(default=None, max_length=LONGUEUR_DESCRIPTION)
    est_publique: bool | None = None


class ElementAjout(BaseModel):
    """Le titre à ajouter, tel que l'app le connaît (fiche ouverte, donc en cache)."""

    type: Literal["serie", "film"]
    reference_tmdb: int


class OrdreElements(BaseModel):
    """Tous les éléments de la collection, dans le nouvel ordre."""

    ids_elements: list[int]


class ElementPublic(BaseModel):
    id_element: int
    position: int
    type: Literal["serie", "film"]
    reference_tmdb: int
    titre: str
    affiche: str | None
    date_sortie: date | None
    note_moyenne: float | None


class CollectionResume(BaseModel):
    """Une collection dans une liste : de quoi afficher une carte."""

    id_collection: int
    nom: str
    description: str | None
    est_publique: bool
    auteur: AuteurAvis
    nombre_elements: int
    nombre_likes: int
    je_like: bool
    # collage de couverture : les affiches des premiers titres, dans l'ordre
    # (NB_AFFICHES au plus)
    affiches: list[str]
    # genres les plus présents dans la collection
    genres: list[str]
    date_creation: datetime
    date_modification: datetime
    # renseigné seulement quand on demande « mes collections » pour un titre :
    # la collection contient-elle déjà ce titre ?
    contient: bool | None = None


class CollectionDetail(CollectionResume):
    elements: list[ElementPublic]
    lien: str | None  # lien de partage ; None tant qu'elle est privée
