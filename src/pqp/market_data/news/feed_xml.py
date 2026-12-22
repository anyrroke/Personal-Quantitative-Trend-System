"""Safe parsing of public RSS / Atom feeds (SEC EDGAR, PR Newswire).

The standard-library XML parser expands internal entities, so a feed carrying a DOCTYPE or an
ENTITY declaration is refused before parsing (no entity-expansion / external-entity attack
surface); real news feeds never need either."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

ATOM = "{http://www.w3.org/2005/Atom}"
_FORBIDDEN = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


class FeedFormatError(ValueError):
    pass


def parse(content: bytes | str) -> ET.Element:
    raw = content.encode() if isinstance(content, str) else content
    if _FORBIDDEN.search(raw):
        raise FeedFormatError("feed declares a DOCTYPE / ENTITY: refused")
    try:
        return ET.fromstring(raw)  # DOCTYPE / ENTITY refused above
    except ET.ParseError as exc:
        raise FeedFormatError(f"feed is not well-formed XML: {exc}") from None


def text_of(html_or_text: str | None) -> str | None:
    """HTML fragment -> plain text (tags dropped, entities decoded, whitespace collapsed)."""
    if not html_or_text:
        return None
    out = _SPACE.sub(" ", html.unescape(_TAGS.sub(" ", html.unescape(html_or_text)))).strip()
    return out or None


def rfc822(value: str | None) -> datetime | None:
    """RSS pubDate; None when missing, unparseable or without a time zone."""
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError):
        return None
    return dt.astimezone(UTC) if dt.tzinfo else None


def iso(value: str | None) -> datetime | None:
    """Atom <updated>; None when missing, unparseable or without a time zone."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else None
