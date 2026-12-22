"""/auth: login, refresh, logout, me. Tokens only ever travel in HttpOnly cookies."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from pqp.api.deps import ACCESS_COOKIE, REFRESH_COOKIE, Container, Reader
from pqp.api.envelope import envelope
from pqp.api.errors import ApiError
from pqp.api.schemas import AuthOut, Envelope, LoginIn
from pqp.auth.models import Principal
from pqp.auth.service import AuthError, IssuedSession
from pqp.services.result import ContractStatus, ServiceResult

router = APIRouter(prefix="/auth", tags=["auth"])
ACCESS_PATH = "/"
REFRESH_PATH = "/api/v1/auth"


def _user(p: Principal) -> ServiceResult[dict[str, Any]]:
    data = {
        "user": {
            "id": p.user_id,
            "username": p.username,
            "permissions": sorted(x.value for x in p.permissions),
        }
    }
    return ServiceResult(ContractStatus.OK, data, sources=("auth",))


def _set_cookies(response: Response, s: IssuedSession, c: Container) -> None:
    response.set_cookie(
        ACCESS_COOKIE,
        s.access_token,
        max_age=c.config.access_ttl_seconds,
        path=ACCESS_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        s.refresh_token,
        max_age=c.config.refresh_ttl_seconds,
        path=REFRESH_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(
        ACCESS_COOKIE, path=ACCESS_PATH, secure=True, httponly=True, samesite="strict"
    )
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_PATH, secure=True, httponly=True, samesite="strict"
    )


def _client(request: Request) -> str | None:
    return request.client.host if request.client else None


def _raise(exc: AuthError) -> ApiError:
    if exc.code == "RATE_LIMITED":
        return ApiError(429, str(exc))
    return ApiError(
        401,
        "invalid username or password"
        if exc.code == "INVALID_CREDENTIALS"
        else "not authenticated",
    )


@router.post("/login", response_model=Envelope[AuthOut])
def login(body: LoginIn, request: Request, response: Response, c: Container) -> dict[str, Any]:
    try:
        session = c.auth.login(body.username, body.password, _client(request))
    except AuthError as exc:
        raise _raise(exc) from None
    _set_cookies(response, session, c)
    return envelope(request, _user(session.principal))


@router.post("/refresh", response_model=Envelope[AuthOut])
def refresh(request: Request, response: Response, c: Container) -> dict[str, Any]:
    try:
        session = c.auth.refresh(request.cookies.get(REFRESH_COOKIE), _client(request))
    except AuthError as exc:
        raise _raise(exc) from None
    _set_cookies(response, session, c)
    return envelope(request, _user(session.principal))


@router.post("/logout", response_model=Envelope[None])
def logout(request: Request, response: Response, c: Container) -> dict[str, Any]:
    done = c.auth.logout(
        request.cookies.get(ACCESS_COOKIE), request.cookies.get(REFRESH_COOKIE), _client(request)
    )
    if not done:
        raise ApiError(401, "not authenticated")
    _clear_cookies(response)
    return envelope(request, ServiceResult(ContractStatus.OK, None, sources=("auth",)))


@router.get("/me", response_model=Envelope[AuthOut])
def me(request: Request, p: Reader) -> dict[str, Any]:
    return envelope(request, _user(p))
