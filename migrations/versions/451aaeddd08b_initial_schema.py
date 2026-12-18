"""initial schema

Revision ID: 451aaeddd08b
Revises:
Create Date: 2026-12-18 22:33:25.245870

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "451aaeddd08b"
down_revision = None
branch_labels = None
depends_on = None


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _column_names(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {i["name"] for i in sa.inspect(bind).get_indexes(table)}


def upgrade():
    bind = op.get_bind()
    tables = _table_names(bind)

    if "agendas" not in tables:
        op.create_table(
            "agendas",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("slug", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("kind", sa.Text(), nullable=False),
            sa.Column("scraper_package", sa.Text(), nullable=True),
            sa.Column("notify_email", sa.Text(), nullable=True),
            sa.Column("active", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("slug"),
        )

    if "settings" not in tables:
        op.create_table(
            "settings",
            sa.Column("key", sa.Text(), nullable=False),
            sa.Column("value", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("key"),
        )

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("email", sa.Text(), nullable=False),
            sa.Column("password_hash", sa.Text(), nullable=False),
            sa.Column("is_superadmin", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("email"),
        )

    if "agenda_members" not in tables:
        op.create_table(
            "agenda_members",
            sa.Column("agenda_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("role", sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(["agenda_id"], ["agendas.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("agenda_id", "user_id"),
        )

    if "events" not in tables:
        op.create_table(
            "events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("agenda_id", sa.Integer(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("date_from", sa.Text(), nullable=False),
            sa.Column("date_to", sa.Text(), nullable=False),
            sa.Column("time_text", sa.Text(), nullable=True),
            sa.Column("venue", sa.Text(), nullable=True),
            sa.Column("category", sa.Text(), nullable=True),
            sa.Column("detail_url", sa.Text(), nullable=True),
            sa.Column("price_text", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(["agenda_id"], ["agendas.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )

    if "events" in _table_names(bind):
        if "idx_events_agenda_date" not in _index_names(bind, "events"):
            with op.batch_alter_table("events", schema=None) as batch_op:
                batch_op.create_index(
                    "idx_events_agenda_date", ["agenda_id", "date_from"], unique=False
                )

    if "pending_events" not in tables:
        op.create_table(
            "pending_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("agenda_id", sa.Integer(), nullable=False),
            sa.Column("client_id", sa.Text(), nullable=True),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("date_from", sa.Text(), nullable=False),
            sa.Column("date_to", sa.Text(), nullable=False),
            sa.Column("time_text", sa.Text(), nullable=True),
            sa.Column("venue", sa.Text(), nullable=True),
            sa.Column("category", sa.Text(), nullable=True),
            sa.Column("detail_url", sa.Text(), nullable=True),
            sa.Column("price_text", sa.Text(), nullable=True),
            sa.Column("sender_name", sa.Text(), nullable=True),
            sa.Column("sender_note", sa.Text(), nullable=True),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("published_event_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=True),
            sa.Column("reviewed_at", sa.Text(), nullable=True),
            sa.Column("reviewed_by", sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(["agenda_id"], ["agendas.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["published_event_id"], ["events.id"], ondelete="SET NULL"
            ),
            sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    else:
        cols = _column_names(bind, "pending_events")
        if "client_id" not in cols:
            with op.batch_alter_table("pending_events", schema=None) as batch_op:
                batch_op.add_column(sa.Column("client_id", sa.Text(), nullable=True))
        if "published_event_id" not in cols:
            with op.batch_alter_table("pending_events", schema=None) as batch_op:
                batch_op.add_column(
                    sa.Column("published_event_id", sa.Integer(), nullable=True)
                )
        if "updated_at" not in cols:
            with op.batch_alter_table("pending_events", schema=None) as batch_op:
                batch_op.add_column(sa.Column("updated_at", sa.Text(), nullable=True))

    if "pending_events" in _table_names(bind):
        if "idx_pending_agenda_status" not in _index_names(bind, "pending_events"):
            with op.batch_alter_table("pending_events", schema=None) as batch_op:
                batch_op.create_index(
                    "idx_pending_agenda_status",
                    ["agenda_id", "status"],
                    unique=False,
                )
        # Partial unique index (SQLite) for client_id upserts.
        op.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_agenda_client
                ON pending_events(agenda_id, client_id)
                WHERE client_id IS NOT NULL
            """
        )


def downgrade():
    op.execute("DROP INDEX IF EXISTS idx_pending_agenda_client")
    with op.batch_alter_table("pending_events", schema=None) as batch_op:
        batch_op.drop_index("idx_pending_agenda_status")
    op.drop_table("pending_events")
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_index("idx_events_agenda_date")
    op.drop_table("events")
    op.drop_table("agenda_members")
    op.drop_table("users")
    op.drop_table("settings")
    op.drop_table("agendas")
