"""base: the first revision, with no operations

Revision ID: 0001
Revises:
Create Date: 2026-12-06

The schema of velpay starts here. The revision creates nothing: it gives the
migrations one head, so that ``/ready`` measures the database against it and
the cycle upgrade -> downgrade -> upgrade has a step to take.
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
