"""Add translated lecture question text

Revision ID: a26affd549b2
Revises: 8470675b29fe
Create Date: 2026-12-11 17:21:06.624152

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a26affd549b2"
down_revision: Union[str, None] = "8470675b29fe"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Resolves CodeQL's py/unused-global-variable
    _ = revision, down_revision, branch_labels, depends_on
    op.add_column(
        "lecture_slide_translations",
        sa.Column("question_texts", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("lecture_slide_translations", "question_texts")
