"""SQLAlchemy models — used when Flask-Migrate is installed."""

from __future__ import annotations

from eventos_app.extensions import MIGRATE_AVAILABLE, db

if MIGRATE_AVAILABLE:

    class Agenda(db.Model):
        __tablename__ = "agendas"

        id = db.Column(db.Integer, primary_key=True)
        slug = db.Column(db.Text, nullable=False, unique=True)
        name = db.Column(db.Text, nullable=False)
        kind = db.Column(db.Text, nullable=False)  # scraper | curated
        scraper_package = db.Column(db.Text)
        notify_email = db.Column(db.Text)
        active = db.Column(db.Integer, nullable=False, default=1)
        created_at = db.Column(db.Text, nullable=False)

    class User(db.Model):
        __tablename__ = "users"

        id = db.Column(db.Integer, primary_key=True)
        email = db.Column(db.Text, nullable=False, unique=True)
        password_hash = db.Column(db.Text, nullable=False)
        is_superadmin = db.Column(db.Integer, nullable=False, default=0)
        created_at = db.Column(db.Text, nullable=False)

    class AgendaMember(db.Model):
        __tablename__ = "agenda_members"

        agenda_id = db.Column(
            db.Integer, db.ForeignKey("agendas.id", ondelete="CASCADE"), primary_key=True
        )
        user_id = db.Column(
            db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        )
        role = db.Column(db.Text, nullable=False)  # editor | admin_agenda

    class Event(db.Model):
        __tablename__ = "events"

        id = db.Column(db.Integer, primary_key=True)
        agenda_id = db.Column(
            db.Integer, db.ForeignKey("agendas.id", ondelete="CASCADE"), nullable=False
        )
        title = db.Column(db.Text, nullable=False)
        date_from = db.Column(db.Text, nullable=False)
        date_to = db.Column(db.Text, nullable=False)
        time_text = db.Column(db.Text)
        venue = db.Column(db.Text)
        category = db.Column(db.Text)
        detail_url = db.Column(db.Text)
        price_text = db.Column(db.Text)
        created_by = db.Column(
            db.Integer, db.ForeignKey("users.id", ondelete="SET NULL")
        )
        created_at = db.Column(db.Text, nullable=False)
        updated_at = db.Column(db.Text, nullable=False)

        __table_args__ = (
            db.Index("idx_events_agenda_date", "agenda_id", "date_from"),
        )

    class Setting(db.Model):
        __tablename__ = "settings"

        key = db.Column(db.Text, primary_key=True)
        value = db.Column(db.Text, nullable=False)

    class PendingEvent(db.Model):
        __tablename__ = "pending_events"

        id = db.Column(db.Integer, primary_key=True)
        agenda_id = db.Column(
            db.Integer, db.ForeignKey("agendas.id", ondelete="CASCADE"), nullable=False
        )
        client_id = db.Column(db.Text)
        title = db.Column(db.Text, nullable=False)
        date_from = db.Column(db.Text, nullable=False)
        date_to = db.Column(db.Text, nullable=False)
        time_text = db.Column(db.Text)
        venue = db.Column(db.Text)
        category = db.Column(db.Text)
        detail_url = db.Column(db.Text)
        price_text = db.Column(db.Text)
        sender_name = db.Column(db.Text)
        sender_note = db.Column(db.Text)
        status = db.Column(db.Text, nullable=False, default="pending")
        published_event_id = db.Column(
            db.Integer, db.ForeignKey("events.id", ondelete="SET NULL")
        )
        created_at = db.Column(db.Text, nullable=False)
        updated_at = db.Column(db.Text)
        reviewed_at = db.Column(db.Text)
        reviewed_by = db.Column(
            db.Integer, db.ForeignKey("users.id", ondelete="SET NULL")
        )

        __table_args__ = (
            db.Index("idx_pending_agenda_status", "agenda_id", "status"),
        )
