"""collections : listes de séries et de films des utilisateurs

Revision ID: d8e4b2a1c9f0
Revises: c3f1a9d27e58
Create Date: 2026-12-17 12:00:00

Sûre sur une base en service : trois tables neuves, une colonne nullable sur
`signalement`, et une contrainte de cible élargie que toutes les lignes
existantes (un avis OU une personne) respectent déjà.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd8e4b2a1c9f0'
down_revision: Union[str, Sequence[str], None] = 'c3f1a9d27e58'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'collection',
        sa.Column('id_collection', sa.Integer(), nullable=False),
        sa.Column('id_utilisateur', sa.Integer(), nullable=False),
        sa.Column('nom', sa.String(length=80), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('est_publique', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('date_creation', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('date_modification', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['id_utilisateur'], ['utilisateur.id_utilisateur'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_collection'),
    )
    op.create_index('idx_collection_utilisateur', 'collection', ['id_utilisateur'])

    op.create_table(
        'element_collection',
        sa.Column('id_element', sa.Integer(), nullable=False),
        sa.Column('id_collection', sa.Integer(), nullable=False),
        sa.Column('id_serie', sa.Integer(), nullable=True),
        sa.Column('id_film', sa.Integer(), nullable=True),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('date_ajout', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('(id_serie IS NOT NULL)::int + (id_film IS NOT NULL)::int = 1',
                           name='chk_element_cible'),
        sa.ForeignKeyConstraint(['id_collection'], ['collection.id_collection'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['id_film'], ['film.id_film'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['id_serie'], ['serie.id_serie'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_element'),
        sa.UniqueConstraint('id_collection', 'id_film', name='uq_element_film'),
        sa.UniqueConstraint('id_collection', 'id_serie', name='uq_element_serie'),
    )

    op.create_table(
        'like_collection',
        sa.Column('id_utilisateur', sa.Integer(), nullable=False),
        sa.Column('id_collection', sa.Integer(), nullable=False),
        sa.Column('date_like', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['id_collection'], ['collection.id_collection'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['id_utilisateur'], ['utilisateur.id_utilisateur'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id_utilisateur', 'id_collection'),
    )
    op.create_index('idx_like_collection', 'like_collection', ['id_collection'])

    op.add_column('signalement', sa.Column('id_collection', sa.Integer(), nullable=True))
    op.create_foreign_key('signalement_id_collection_fkey', 'signalement', 'collection',
                          ['id_collection'], ['id_collection'], ondelete='CASCADE')
    op.drop_constraint('chk_signalement_cible', 'signalement', type_='check')
    op.create_check_constraint(
        'chk_signalement_cible', 'signalement',
        '(id_avis IS NOT NULL)::int + (id_collection IS NOT NULL)::int '
        '+ (id_vise IS NOT NULL)::int = 1')


def downgrade() -> None:
    # les signalements de collections n'ont pas de place dans l'ancien schéma
    op.execute('DELETE FROM signalement WHERE id_collection IS NOT NULL')
    op.drop_constraint('chk_signalement_cible', 'signalement', type_='check')
    op.create_check_constraint(
        'chk_signalement_cible', 'signalement',
        '(id_avis IS NOT NULL)::int + (id_vise IS NOT NULL)::int = 1')
    op.drop_constraint('signalement_id_collection_fkey', 'signalement', type_='foreignkey')
    op.drop_column('signalement', 'id_collection')
    op.drop_index('idx_like_collection', table_name='like_collection')
    op.drop_table('like_collection')
    op.drop_table('element_collection')
    op.drop_index('idx_collection_utilisateur', table_name='collection')
    op.drop_table('collection')
