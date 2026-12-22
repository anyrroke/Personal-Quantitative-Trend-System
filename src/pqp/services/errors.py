"""Controlled service errors (mapped to HTTP status codes by the entry layer)."""

from __future__ import annotations


class ServiceError(Exception):
    """Base class: the message is safe to show (no secrets, no stack, no config values)."""


class NotFoundError(ServiceError):
    def __init__(self, resource: str, key: object) -> None:
        self.resource = resource
        super().__init__(f"{resource} {key!s} not found")


class InvalidRequestError(ServiceError):
    """The request itself is malformed (e.g. an invalid pagination cursor)."""
