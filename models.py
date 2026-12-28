from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Integer, String, Text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_id: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    experience: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    post_prompt_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    raw_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class EngagementEvent(Base):
    __tablename__ = "engagement_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    event_type: Mapped[str] = mapped_column(String(64))
    experience: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Indexed: the retention prune in routes/api.py filters on created_at
    # on every write, and would be a full-table scan on Postgres without it.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AppSecret(Base):
    """Auto-provisioned server-side secrets, so the app is not one unset
    environment variable away from a silent failure.

    Only ever holds secrets this app generates for itself (SWML basic auth,
    the post-prompt callback password, the admin password). A visitor's
    SignalWire token is NEVER written here — connected-space credentials stay
    in process memory and never reach the database or disk.

    An explicit environment variable always wins; a row is only consulted
    when the corresponding env var is unset. Delete a row to rotate.
    """
    __tablename__ = "app_secrets"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkshopLine(Base):
    """A dedicated inbound PSTN line for one workshop step, pinned once.

    These are the numbers printed on every step card. They live on the app's
    OWN (house) space, so calling in never requires a login — that is the whole
    point of them (see tests/test_inbound_ungated.py).

    WHY the target URL is stored and never silently rewritten: the app is
    served on several domains, and `settings.app_url` is whatever the running
    process happens to think it is — behind a dev tunnel that is an
    ephemeral `*.trycloudflare.com` host. The normal handler path
    (_ensure_handler_with_client) repoints a resource whenever the URL drifts,
    which for these lines would mean the last process to boot silently
    redirects four live phone numbers at its own hostname. So `app_url` here
    records the canonical host these lines were provisioned against, and
    ensure_workshop_line() refuses to change it without an explicit repoint.

    Not secret: `app_url` is the bare canonical origin, with no SWML basic-auth
    userinfo in it. The credentials are re-derived at provisioning time from
    app_secrets, so rotating them never leaves a stale password sitting in this
    table.
    """
    __tablename__ = "workshop_lines"
    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    e164: Mapped[str] = mapped_column(String(20))
    resource_id: Mapped[str] = mapped_column(String(64))
    app_url: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ConnectedSpace(Base):
    __tablename__ = "connected_spaces"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    space_name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    workshop_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GuideQuestion(Base):
    """A question the staging workshop's SignalWire guide could not answer.

    kind "no_docs_match": the knowledge search found nothing, recorded
    automatically -- the list of what the docs and FAQ are missing.
    kind "escalated": the caller asked for the SignalWire team to follow up,
    with the name and contact they gave.
    """
    __tablename__ = "guide_questions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    question: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact: Mapped[str | None] = mapped_column(String(200), nullable=True)
    call_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ChessGame(Base):
    """One game of the Chess demo, for its leaderboard and move stats.

    Upstream (signalwire-demos/chess) kept this in a SQLite file under /tmp,
    which every deploy wiped. A row is written once the game has a move (or a
    result) and updated as it goes; the live board itself stays in memory
    (experiences/chess/state.py). `id` is a random per-game record id, never
    the game id the page holds, so a row cannot be used to reach a live game.
    `player_name` is validated before it is stored (leaderboard.clean_name)
    and is "" for a guest; guests still count toward Sigmond's record.
    """
    __tablename__ = "chess_games"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    player_name: Mapped[str] = mapped_column(String(32), default="", index=True)
    difficulty: Mapped[str] = mapped_column(String(16))
    player_color: Mapped[str] = mapped_column(String(8))
    result: Mapped[str | None] = mapped_column(String(8), nullable=True)
    plies: Mapped[int] = mapped_column(Integer, default=0)
    voice_moves: Mapped[int] = mapped_column(Integer, default=0)
    click_moves: Mapped[int] = mapped_column(Integer, default=0)
    engine_moves: Mapped[int] = mapped_column(Integer, default=0)


class DemoSetting(Base):
    """An admin's on/off switch for one demo (the Fleet page's toggles).

    Only rows for demos an admin has touched exist; a demo with no row is on.
    Kept in the database rather than the environment so a demo can be pulled
    mid-event without a redeploy, and so the choice survives the next one.
    """
    __tablename__ = "demo_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
