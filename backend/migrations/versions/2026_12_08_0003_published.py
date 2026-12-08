"""published: what the instance was last told of its profile

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-08

One row (DM-259): the sha256 of the canonical JSON of the last body of
``profile.changed`` -- the body of ``GET /v1/profile`` (contract 4.7). The
publisher takes it ``FOR UPDATE``, compares, and writes the fact and the new
hash in one transaction; the same body is never published twice. ``NULL`` --
nothing published yet: the first start publishes.

The row is the publisher's alone; it is taken before the feed (the order of
locks of app/models.py). It is never deleted.

``downgrade`` drops it: there is no live payment yet (TZ 15.1).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    """
CREATE TABLE published (
    id boolean NOT NULL,
    body_hash text,
    CONSTRAINT pk_published PRIMARY KEY (id),
    CONSTRAINT ck_published_id CHECK (id),
    CONSTRAINT ck_published_body_hash CHECK (body_hash ~ '^sha256:[0-9a-f]{64}$')
)
""",
    "INSERT INTO published (id, body_hash) VALUES (true, NULL)",
    """
CREATE TRIGGER published_no_delete BEFORE DELETE ON published
    FOR EACH ROW EXECUTE FUNCTION velpay_refuse()
""",
    """
CREATE TRIGGER published_no_truncate BEFORE TRUNCATE ON published
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse()
""",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE published")
