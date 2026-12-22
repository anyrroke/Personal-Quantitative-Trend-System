"""Shared building blocks for vendor-neutral domain models."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# Rejects naive datetimes, normalises everything else to UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
SourceCode = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]


class DomainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourcedData(DomainModel):
    """A normalized record from one data source (layers `md` / `fund` / `macro`).

    Layers: raw (vendor bytes, raw.payloads) -> normalized (these models, one row per
    source) -> curated (best value across sources). Normalized records point back to their
    raw payload via raw_ref_id and never hold cross-source decisions.
    """

    source: SourceCode
    source_ts: UtcDatetime
    received_at: UtcDatetime
    raw_ref_id: int | None = None

    @property
    def latency(self) -> timedelta:
        return self.received_at - self.source_ts


class SourcedRecord(SourcedData):
    """Normalized record about one registered instrument."""

    instrument_id: int
