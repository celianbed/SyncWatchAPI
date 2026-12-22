"""profil partageable par lien, titres préférés épinglés

Revision ID: a9c4e7f1b2d3
Revises: e5c1f7a3b9d2
Create Date: 2026-12-22 23:30:00

Sûre sur une base en service :
- `utilisateur.profil_partage` est ajoutée avec une valeur par défaut constante,
  que Postgres pose sans réécrire la table. Elle vaut `false` pour tout le
  monde : aucun profil existant ne devient visible sur le web ;
- `titre_epingle` est une table neuve.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9c4e7f1b2d3'
down_revision: Union[str, Sequence[str], None] = 'e5c1f7a3b9d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('utilisateur', sa.Column(
        'profil_partage', sa.Boolean(), server_default='false', nullable=False))
    op.create_table(
        'titre_epingle',
        sa.Column('id_utilisateur', sa.Integer(), nullable=False),
        sa.Column('type', sa.String(length=5), nullable=False),
        sa.Column('rang', sa.SmallInteger(), nullable=False),
        sa.Column('id_serie', sa.Integer(), nullable=True),
        sa.Column('id_film', sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "(type = 'serie' AND id_serie IS NOT NULL AND id_film IS NULL)"
            " OR (type = 'film' AND id_film IS NOT NULL AND id_serie IS NULL)",
            name='chk_epingle_cible'),
        sa.CheckConstraint('rang BETWEEN 1 AND 3', name='chk_epingle_rang'),
        sa.ForeignKeyConstraint(['id_utilisateur'], ['utilisateur.id_utilisateur'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['id_serie'], ['serie.id_serie'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['id_film'], ['film.id_film'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_utilisateur', 'type', 'rang'),
        sa.UniqueConstraint('id_utilisateur', 'id_serie', name='uq_epingle_serie'),
        sa.UniqueConstraint('id_utilisateur', 'id_film', name='uq_epingle_film'))


def downgrade() -> None:
    op.drop_table('titre_epingle')
    op.drop_column('utilisateur', 'profil_partage')
