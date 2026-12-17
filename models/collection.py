# models/collection.py — listes de séries et de films créées par les utilisateurs.
#
# Une collection appartient à une personne, mélange séries et films dans l'ordre
# qu'elle choisit, et peut être rendue publique : les autres la voient alors sur
# son profil et peuvent la liker. Nom et description sont du texte publié par
# un utilisateur : ils relèvent de la modération (filtre, signalement, blocage).
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, Index,
                        Integer, String, Text, UniqueConstraint, func)
from sqlalchemy.orm import Mapped, mapped_column

from db.database import Base


class Collection(Base):
    __tablename__ = "collection"

    id_collection: Mapped[int] = mapped_column(primary_key=True)
    id_utilisateur: Mapped[int] = mapped_column(
        ForeignKey("utilisateur.id_utilisateur", ondelete="CASCADE"))
    nom: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(Text)
    # privée par défaut : rendre public est un choix explicite
    est_publique: Mapped[bool] = mapped_column(Boolean, server_default="false")
    date_creation: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())
    # touchée aussi quand le contenu change : sert à trier « mes collections »
    date_modification: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("idx_collection_utilisateur", "id_utilisateur"),
    )


class ElementCollection(Base):
    """Une série OU un film dans une collection, à une position donnée."""

    __tablename__ = "element_collection"

    id_element: Mapped[int] = mapped_column(primary_key=True)
    id_collection: Mapped[int] = mapped_column(
        ForeignKey("collection.id_collection", ondelete="CASCADE"))
    id_serie: Mapped[int | None] = mapped_column(
        ForeignKey("serie.id_serie", ondelete="CASCADE"))
    id_film: Mapped[int | None] = mapped_column(
        ForeignKey("film.id_film", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    date_ajout: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "(id_serie IS NOT NULL)::int + (id_film IS NOT NULL)::int = 1",
            name="chk_element_cible"),
        # pas deux fois le même titre (NULL ≠ NULL : la contrainte ne joue que
        # sur la colonne renseignée)
        UniqueConstraint("id_collection", "id_serie", name="uq_element_serie"),
        UniqueConstraint("id_collection", "id_film", name="uq_element_film"),
    )


class LikeCollection(Base):
    __tablename__ = "like_collection"

    id_utilisateur: Mapped[int] = mapped_column(
        ForeignKey("utilisateur.id_utilisateur", ondelete="CASCADE"), primary_key=True)
    id_collection: Mapped[int] = mapped_column(
        ForeignKey("collection.id_collection", ondelete="CASCADE"), primary_key=True)
    date_like: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # « combien de likes a cette collection »
        Index("idx_like_collection", "id_collection"),
    )
