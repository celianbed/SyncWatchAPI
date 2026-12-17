"""like de collection notifié, séries « à voir » commencées passées en cours

Revision ID: e5c1f7a3b9d2
Revises: d8e4b2a1c9f0
Create Date: 2026-12-17 20:00:00

Sûre sur une base en service :
- `notification.id_collection` est une colonne nullable neuve ;
- les deux contraintes réécrites ne font qu'élargir : toutes les lignes
  existantes ont `id_collection` NULL et un type déjà permis ;
- la mise à jour des suivis ne touche que les séries « à voir » dont
  l'utilisateur a déjà vu un épisode (une seule en prod au 17/12/2026). Elle
  suit la règle que l'API applique désormais en cochant un épisode : sans
  elle, ces séries disparaîtraient de « À regarder ce soir », qui ne montre
  plus que les séries en cours.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e5c1f7a3b9d2'
down_revision: Union[str, Sequence[str], None] = 'd8e4b2a1c9f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TYPES_AVANT = ("'nouvel_episode','nouvelle_saison','sortie_film','systeme',"
               "'rappel','abonnement','recommandation'")
CIBLE_AVANT = ("(id_episode IS NOT NULL)::int + (id_serie IS NOT NULL)::int "
               "+ (id_film IS NOT NULL)::int <= 1")


def upgrade() -> None:
    op.add_column('notification', sa.Column('id_collection', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_notification_collection', 'notification', 'collection',
                          ['id_collection'], ['id_collection'], ondelete='CASCADE')

    op.drop_constraint('chk_type_notif', 'notification', type_='check')
    op.create_check_constraint('chk_type_notif', 'notification',
                               f"type IN ({TYPES_AVANT},'like_collection')")
    op.drop_constraint('chk_notif_cible', 'notification', type_='check')
    op.create_check_constraint(
        'chk_notif_cible', 'notification',
        CIBLE_AVANT.replace(" <= 1", " + (id_collection IS NOT NULL)::int <= 1"))

    op.execute("""
        UPDATE suivre_serie s SET statut_suivi = 'en_cours'
        WHERE s.statut_suivi = 'a_voir' AND EXISTS (
            SELECT 1 FROM visionner_episode v
            JOIN episode e ON e.id_episode = v.id_episode
            JOIN saison sa ON sa.id_saison = e.id_saison
            WHERE v.id_utilisateur = s.id_utilisateur AND sa.id_serie = s.id_serie)
    """)


def downgrade() -> None:
    # les suivis repassés en cours le restent : c'est leur vrai état
    op.execute("DELETE FROM notification WHERE type = 'like_collection'")
    op.drop_constraint('chk_notif_cible', 'notification', type_='check')
    op.create_check_constraint('chk_notif_cible', 'notification', CIBLE_AVANT)
    op.drop_constraint('chk_type_notif', 'notification', type_='check')
    op.create_check_constraint('chk_type_notif', 'notification', f"type IN ({TYPES_AVANT})")
    op.drop_constraint('fk_notification_collection', 'notification', type_='foreignkey')
    op.drop_column('notification', 'id_collection')
