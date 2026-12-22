"""Exception -> contract error format. Never a stack trace, secret or config value."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from pqp.api.envelope import error_response, request_id
from pqp.services.errors import InvalidRequestError, NotFoundError, ServiceError

log = logging.getLogger(__name__)
MAX_VALIDATION_ITEMS = 10


class ApiError(Exception):
    def __init__(self, status_code: int, message: str, code: str | None = None) -> None:
        self.status_code, self.message, self.code = status_code, message, code
        super().__init__(message)


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for e in exc.errors()[:MAX_VALIDATION_ITEMS]:  # location + reason only, never the input
        loc = ".".join(str(x) for x in e.get("loc", ()))
        parts.append(f"{loc}: {e.get('msg', 'invalid')}")
    return "; ".join(parts) or "invalid request"


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.message, request_id(request), exc.code)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(422, _validation_message(exc), request_id(request))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = {404: "not found", 405: "method not allowed"}.get(exc.status_code, "error")
        return error_response(exc.status_code, message, request_id(request))

    @app.exception_handler(NotFoundError)
    async def _not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        return error_response(404, str(exc), request_id(request))

    @app.exception_handler(InvalidRequestError)
    async def _invalid(request: Request, exc: InvalidRequestError) -> JSONResponse:
        return error_response(400, str(exc), request_id(request))

    @app.exception_handler(ServiceError)
    async def _service(request: Request, exc: ServiceError) -> JSONResponse:
        return error_response(400, str(exc), request_id(request))

    @app.exception_handler(ResponseValidationError)
    async def _response(request: Request, exc: ResponseValidationError) -> JSONResponse:
        log.error("response failed contract validation request_id=%s", request_id(request))
        return error_response(500, "internal error", request_id(request))
