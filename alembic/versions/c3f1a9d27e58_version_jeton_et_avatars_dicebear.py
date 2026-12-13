"""version de jeton (révocation des sessions) + avatars limités à DiceBear

Revision ID: c3f1a9d27e58
Revises: 7baa43454173
Create Date: 2026-12-13 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3f1a9d27e58'
down_revision: Union[str, Sequence[str], None] = '7baa43454173'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# même valeur que schemas/utilisateur.py (PREFIXE_AVATAR) — recopiée et non
# importée : une migration doit rester figée même si le code bouge ensuite.
PREFIXE_AVATAR = "https://api.dicebear.com/9.x/"


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('utilisateur', sa.Column(
        'version_jeton', sa.Integer(), server_default='0', nullable=False))
    # L'API acceptait n'importe quelle URL d'avatar : une image hébergée par un
    # tiers relevait l'IP de chaque personne affichant le profil. Les avatars
    # hors DiceBear (seuls proposés par l'app) sont retirés ; l'app affiche
    # alors les initiales.
    op.execute(sa.text(
        "UPDATE utilisateur SET avatar = NULL "
        "WHERE avatar IS NOT NULL AND left(avatar, :n) <> :prefixe"
    ).bindparams(n=len(PREFIXE_AVATAR), prefixe=PREFIXE_AVATAR))


def downgrade() -> None:
    """Downgrade schema (les avatars retirés ne reviennent pas)."""
    op.drop_column('utilisateur', 'version_jeton')
