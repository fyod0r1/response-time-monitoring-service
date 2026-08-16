"""Use explicit source ticket identifiers.

Revision ID: 20260816_0002
Revises: 20260816_0001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20260816_0002"
down_revision: str | None = "20260816_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "inbound_events",
        "ticket_external_id",
        new_column_name="source_ticket_id",
    )
    op.alter_column(
        "tickets",
        "external_id",
        new_column_name="source_ticket_id",
    )
    op.execute(
        "ALTER TABLE tickets RENAME CONSTRAINT "
        "tickets_external_id_key TO uq_tickets_source_ticket_id"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE tickets RENAME CONSTRAINT "
        "uq_tickets_source_ticket_id TO tickets_external_id_key"
    )
    op.alter_column(
        "tickets",
        "source_ticket_id",
        new_column_name="external_id",
    )
    op.alter_column(
        "inbound_events",
        "source_ticket_id",
        new_column_name="ticket_external_id",
    )
