"""`raw` schema: original vendor responses, append-only (CLAUDE.md 4.4)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Identity,
    Index,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from pqp.storage.models.base import Base, instrument_fk, source_fk

SCHEMA = "raw"


class RawPayload(Base):
    """One vendor response (or one batch of streamed push events).

    UPDATE / DELETE / TRUNCATE are rejected by trigger.
    """

    __tablename__ = "payloads"
    __table_args__ = (
        CheckConstraint("payload_json IS NOT NULL OR payload_text IS NOT NULL", name="has_payload"),
        Index(None, "source", "endpoint", "received_at"),
        Index(None, "instrument_id", "received_at"),
        {"schema": SCHEMA},
    )

    raw_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source: Mapped[str] = source_fk()
    endpoint: Mapped[str] = mapped_column(String(128))
    request_params: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    instrument_id: Mapped[int | None] = instrument_fk(nullable=True)
    received_at: Mapped[datetime]
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    content_type: Mapped[str | None] = mapped_column(String(64))
    payload_json: Mapped[dict[str, Any] | None]
    payload_text: Mapped[str | None] = mapped_column(Text)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(server_default=func.now())
