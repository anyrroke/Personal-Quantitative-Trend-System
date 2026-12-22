"""Contract envelope and error bodies (serialisation only)."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from pqp.services.result import ServiceResult

ERROR_CODES = {
    400: "VALIDATION_ERROR",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "VALIDATION_ERROR",
    413: "VALIDATION_ERROR",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    504: "TIMEOUT",
}


def request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    return rid if isinstance(rid, str) else "unknown"


def envelope(request: Request, result: ServiceResult[Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "meta": {
            "status": result.status.value,
            "trust": result.trust.value,
            "calibration": result.calibration,
            "as_of": result.as_of.isoformat() if result.as_of else None,
            "known_at": result.known_at.isoformat() if result.known_at else None,
            "sources": list(result.sources),
            "flags": list(result.flags),
            "errors": list(result.errors),
            "request_id": request_id(request),
        },
        "data": result.value,
    }
    if result.page is not None:
        body["page"] = {"limit": result.page.limit, "next_cursor": result.page.next_cursor}
    return body


def paged(request: Request, result: ServiceResult[Any], limit: int) -> dict[str, Any]:
    """Paginated endpoints always carry `page` (also when data is null)."""
    body = envelope(request, result)
    body.setdefault("page", {"limit": limit, "next_cursor": None})
    return body


def error_response(
    status_code: int, message: str, rid: str, code: str | None = None
) -> JSONResponse:
    body = {
        "error": {
            "code": code or ERROR_CODES.get(status_code, "INTERNAL_ERROR"),
            "message": message,
            "request_id": rid,
        }
    }
    resp = JSONResponse(body, status_code=status_code)
    resp.headers["X-Request-ID"] = rid
    return resp
