# schemas/profil.py — ce qu'un profil met en avant.
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from models.epingle import MAX_EPINGLES
from schemas.recherche import ResultatRecherche


def _sans_doublon(references: list[int]) -> list[int]:
    if len(set(references)) != len(references):
        raise ValueError("un titre ne peut être épinglé qu'une fois")
    return references


References = Annotated[list[int], Field(max_length=MAX_EPINGLES),
                       AfterValidator(_sans_doublon)]


class EpinglesMaj(BaseModel):
    """Les références TMDB à épingler, dans l'ordre. Remplace tout."""

    series: References = []
    films: References = []


class Epingles(BaseModel):
    series: list[ResultatRecherche]
    films: list[ResultatRecherche]


class Vitrine(BaseModel):
    minutes: int | None  # temps passé : seulement sur son propre profil
    genres: list[str]
    epingles: Epingles


TypeTitre = Literal["serie", "film"]
