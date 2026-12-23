"""Admin authentication (single shared password) and CSRF tokens, stored in a signed session cookie."""

from __future__ import annotations

import hmac
import secrets

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def verify_csrf(request: Request, submitted: str | None) -> None:
    expected = request.session.get("csrf")
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid. Reload the page and try again.")


def check_password(configured: str, submitted: str) -> bool:
    if not configured:
        return False
    return hmac.compare_digest(configured.encode(), submitted.encode())


def is_admin(request: Request) -> bool:
    return bool(request.session.get("admin"))


class LoginRequired(Exception):
    pass


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise LoginRequired()


def login_redirect() -> RedirectResponse:
    return RedirectResponse("/admin/login", status_code=303)


class OrderGuard:
    """Orders from one address on the internet. Generous, because phone companies put many customers behind one address."""

    def __init__(self, most: int = 20, seconds: int = 600):
        self.most, self.seconds, self.seen = most, seconds, {}

    def too_many(self, visitor: str, now: float) -> bool:
        self.seen = {who: times for who, times in self.seen.items() if now - times[-1] < self.seconds}
        recent = [at for at in self.seen.get(visitor, []) if now - at < self.seconds]
        if len(recent) >= self.most:
            return True
        self.seen[visitor] = [*recent, now]
        return False


def visitor_address(request: Request, behind_proxy: bool) -> str:
    """Our own proxy writes the last address in the header; anything before it was typed by the visitor."""
    forwarded = request.headers.get("x-forwarded-for", "") if behind_proxy else ""
    return forwarded.split(",")[-1].strip() or (request.client.host if request.client else "")


class LoginGuard:
    """Closes the login after too many wrong passwords. For everybody at once: behind a proxy, addresses prove little."""

    def __init__(self, limit: int = 10, minutes: int = 15):
        self.limit, self.seconds, self.mistakes = limit, minutes * 60, []

    def closed(self, now: float) -> bool:
        self.mistakes = [at for at in self.mistakes if now - at < self.seconds]
        return len(self.mistakes) >= self.limit

    def wrong(self, now: float) -> None:
        self.mistakes.append(now)

    def right(self) -> None:
        self.mistakes.clear()
