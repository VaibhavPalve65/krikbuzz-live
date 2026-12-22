from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('fan', 'admin')", name="ck_users_role"),
        Index("ix_users_email", "email", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="fan", server_default="fan"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    predictions: Mapped[list[Prediction]] = relationship(back_populates="user")
    chat_messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="user"
    )


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    innings: Mapped[list[Innings]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )
    players: Mapped[list[Player]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )
    balls: Mapped[list[Ball]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )
    predictions: Mapped[list[Prediction]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )
    chat_messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )


class Player(Base):
    __tablename__ = "players"
    __table_args__ = (
        UniqueConstraint("match_id", "id", name="uq_players_match_id_id"),
        UniqueConstraint("match_id", "name", name="uq_players_match_name"),
        Index("ix_players_match_id", "match_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    team_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    match: Mapped[Match] = relationship(back_populates="players")
    batter_balls: Mapped[list[Ball]] = relationship(
        back_populates="batter",
        foreign_keys=lambda: [Ball.match_id, Ball.batter_id],
        viewonly=True,
    )
    bowler_balls: Mapped[list[Ball]] = relationship(
        back_populates="bowler",
        foreign_keys=lambda: [Ball.match_id, Ball.bowler_id],
        viewonly=True,
    )
    dismissed_balls: Mapped[list[Ball]] = relationship(
        back_populates="dismissed_player",
        foreign_keys=lambda: [Ball.match_id, Ball.dismissed_player_id],
        viewonly=True,
    )


class Innings(Base):
    __tablename__ = "innings"
    __table_args__ = (
        UniqueConstraint(
            "match_id", "innings_number", name="uq_innings_match_number"
        ),
        UniqueConstraint("match_id", "id", name="uq_innings_match_id_id"),
        CheckConstraint("innings_number > 0", name="ck_innings_number_positive"),
        Index("ix_innings_match_id", "match_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    innings_number: Mapped[int] = mapped_column(Integer, nullable=False)
    batting_team: Mapped[str] = mapped_column(String(120), nullable=False)
    bowling_team: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)

    match: Mapped[Match] = relationship(back_populates="innings")
    balls: Mapped[list[Ball]] = relationship(
        back_populates="innings",
        cascade="all, delete-orphan",
        foreign_keys="Ball.innings_id",
    )
    predictions: Mapped[list[Prediction]] = relationship(
        back_populates="innings", viewonly=True
    )


class Ball(Base):
    __tablename__ = "balls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["match_id", "innings_id"],
            ["innings.match_id", "innings.id"],
            ondelete="CASCADE",
            name="fk_balls_match_innings",
        ),
        ForeignKeyConstraint(
            ["match_id", "batter_id"],
            ["players.match_id", "players.id"],
            ondelete="RESTRICT",
            name="fk_balls_match_batter",
        ),
        ForeignKeyConstraint(
            ["match_id", "bowler_id"],
            ["players.match_id", "players.id"],
            ondelete="RESTRICT",
            name="fk_balls_match_bowler",
        ),
        ForeignKeyConstraint(
            ["match_id", "dismissed_player_id"],
            ["players.match_id", "players.id"],
            ondelete="RESTRICT",
            name="fk_balls_match_dismissed_player",
        ),
        UniqueConstraint("match_id", "seq", name="uq_balls_match_seq"),
        CheckConstraint(
            "batter_runs >= 0 AND extra_runs >= 0 AND total_runs >= 0",
            name="ck_balls_runs_non_negative",
        ),
        CheckConstraint(
            "total_runs = batter_runs + extra_runs", name="ck_balls_total_runs"
        ),
        CheckConstraint("seq > 0", name="ck_balls_seq_positive"),
        CheckConstraint(
            "delivery_number > 0", name="ck_balls_delivery_number_positive"
        ),
        CheckConstraint("over_number >= 0", name="ck_balls_over_number_non_negative"),
        Index("ix_balls_match_id", "match_id"),
        Index("ix_balls_innings_id", "innings_id"),
        Index("ix_balls_batter_id", "batter_id"),
        Index("ix_balls_bowler_id", "bowler_id"),
        Index("ix_balls_dismissed_player_id", "dismissed_player_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    innings_id: Mapped[int] = mapped_column(Integer, nullable=False)
    batter_id: Mapped[int] = mapped_column(Integer, nullable=False)
    bowler_id: Mapped[int] = mapped_column(Integer, nullable=False)
    dismissed_player_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_number: Mapped[int] = mapped_column(Integer, nullable=False)
    batter_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extra_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extra_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    total_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_legal: Mapped[bool] = mapped_column(nullable=False, default=True)
    wicket_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    match: Mapped[Match] = relationship(back_populates="balls")
    innings: Mapped[Innings] = relationship(
        back_populates="balls", foreign_keys=[innings_id]
    )
    batter: Mapped[Player] = relationship(
        back_populates="batter_balls",
        foreign_keys=[match_id, batter_id],
        viewonly=True,
    )
    bowler: Mapped[Player] = relationship(
        back_populates="bowler_balls",
        foreign_keys=[match_id, bowler_id],
        viewonly=True,
    )
    dismissed_player: Mapped[Player | None] = relationship(
        back_populates="dismissed_balls",
        foreign_keys=[match_id, dismissed_player_id],
        viewonly=True,
    )


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (
        CheckConstraint(
            "bucket IN ('0-5', '6-10', '11+')", name="ck_predictions_bucket"
        ),
        ForeignKeyConstraint(
            ["match_id", "innings_number"],
            ["innings.match_id", "innings.innings_number"],
            ondelete="CASCADE",
            name="fk_predictions_match_innings",
        ),
        UniqueConstraint(
            "user_id",
            "match_id",
            "innings_number",
            "over_number",
            name="uq_predictions_user_match_innings_over",
        ),
        CheckConstraint("innings_number > 0", name="ck_predictions_innings_positive"),
        CheckConstraint("over_number >= 0", name="ck_predictions_over_non_negative"),
        CheckConstraint("points IN (0, 3, 10)", name="ck_predictions_points"),
        Index("ix_predictions_match_id", "match_id"),
        Index("ix_predictions_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    match_id: Mapped[str] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    innings_number: Mapped[int] = mapped_column(Integer, nullable=False)
    over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(String(8), nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    scored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[User] = relationship(back_populates="predictions")
    match: Mapped[Match] = relationship(back_populates="predictions")
    innings: Mapped[Innings] = relationship(
        back_populates="predictions", viewonly=True
    )
class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint(
            "moderation_status IN ('pending', 'approved', 'rejected')",
            name="ck_chat_messages_moderation_status",
        ),
        Index("ix_chat_messages_match_id_created_at", "match_id", "created_at"),
        Index("ix_chat_messages_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    match_id: Mapped[str] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    text: Mapped[str] = mapped_column(String(4000), nullable=False)
    moderation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="chat_messages")
    match: Mapped[Match] = relationship(back_populates="chat_messages")
