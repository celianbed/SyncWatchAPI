# models/epingle.py — les titres préférés épinglés en haut du profil.
from sqlalchemy import CheckConstraint, ForeignKey, SmallInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.database import Base

MAX_EPINGLES = 3  # par type : trois séries et trois films


class TitreEpingle(Base):
    """Une série OU un film épinglé, à un rang donné (1 = le premier).

    Une table à part plutôt qu'un rang sur `suivre_serie` : ne plus suivre une
    série terminée ne doit pas la faire disparaître des préférées.
    """

    __tablename__ = "titre_epingle"

    id_utilisateur: Mapped[int] = mapped_column(
        ForeignKey("utilisateur.id_utilisateur", ondelete="CASCADE"), primary_key=True)
    type: Mapped[str] = mapped_column(String(5), primary_key=True)
    rang: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    id_serie: Mapped[int | None] = mapped_column(
        ForeignKey("serie.id_serie", ondelete="CASCADE"))
    id_film: Mapped[int | None] = mapped_column(
        ForeignKey("film.id_film", ondelete="CASCADE"))

    __table_args__ = (
        CheckConstraint(
            "(type = 'serie' AND id_serie IS NOT NULL AND id_film IS NULL)"
            " OR (type = 'film' AND id_film IS NOT NULL AND id_serie IS NULL)",
            name="chk_epingle_cible"),
        CheckConstraint(f"rang BETWEEN 1 AND {MAX_EPINGLES}", name="chk_epingle_rang"),
        # pas deux fois le même titre (NULL ≠ NULL : ne joue que sur la colonne remplie)
        UniqueConstraint("id_utilisateur", "id_serie", name="uq_epingle_serie"),
        UniqueConstraint("id_utilisateur", "id_film", name="uq_epingle_film"),
    )
