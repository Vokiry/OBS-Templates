"""Security, authentication, and HTTP middleware utilities."""

import hmac
import logging
from urllib.parse import urlparse

from aiohttp import web

log = logging.getLogger("bridge.security")

# Global API key for protecting state-changing and sensitive endpoints
API_KEY: str = ""
REQUIRE_API_KEY = False
ALLOWED_REQUEST_HOSTS = {"127.0.0.1", "localhost", "::1"}
BIND_PORT: int = 8787

# Narrow allowlist of intentionally public read-only GET API endpoints (used by OBS overlays & OAuth)
PUBLIC_GET_API_PATHS = frozenset(
    {
        "/api/da/callback",
        "/api/twitch/badges",
        "/api/resolve-media",
        "/api/7tv/config",
        "/api/7tv/global",
        "/api/media/cover",
        "/api/media/status",
        "/api/media/config",
    }
)

PUBLIC_GET_API_PREFIXES = (
    "/api/7tv/channel/",
    "/api/media/stream/",
)

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

STREAM_MODE_BLOCKED_PREFIXES = (
    "/src/settings",
    "/src/panels",
    "/src/preview",
)


def set_api_key(key: str, require_for_external: bool = False) -> None:
    """Set runtime API key and whether same-origin browser trust is disabled."""
    global API_KEY, REQUIRE_API_KEY
    API_KEY = key
    REQUIRE_API_KEY = require_for_external


def api_key_required() -> bool:
    """Return whether privileged clients must explicitly authenticate."""
    return REQUIRE_API_KEY


def configure_allowed_host(host: str, port: int | None = None) -> None:
    """Pin Host validation to the configured bind address instead of trusting arbitrary hosts."""
    global ALLOWED_REQUEST_HOSTS, BIND_PORT
    normalized = host.strip("[]").lower()
    if normalized in ("0.0.0.0", "::"):
        ALLOWED_REQUEST_HOSTS = set()  # External mode additionally requires the session key.
    elif normalized in ("127.0.0.1", "localhost", "::1"):
        ALLOWED_REQUEST_HOSTS = {"127.0.0.1", "localhost", "::1"}
    else:
        ALLOWED_REQUEST_HOSTS = {normalized}
    if port is not None:
        BIND_PORT = int(port)


def get_bind_port() -> int:
    """Return configured server bind port."""
    return BIND_PORT


def get_api_key() -> str:
    """Get current runtime API key."""
    return API_KEY


def mask_secret(value: str) -> str:
    """Mask sensitive credentials without exposing any original characters."""
    return "********" if value else ""


def is_same_origin(request: web.Request, source: str) -> bool:
    """Compare an Origin/Referer with the request scheme, host, and effective port."""
    if not source:
        return False
    try:
        parsed = urlparse(source)
        request_url = request.url
        request_host = (request_url.host or "").strip("[]").lower()
        if ALLOWED_REQUEST_HOSTS and request_host not in ALLOWED_REQUEST_HOSTS:
            return False
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        source_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        request_port = request_url.port or (443 if request_url.scheme == "https" else 80)
        return (
            parsed.scheme == request_url.scheme
            and parsed.hostname.lower() == (request_url.host or "").lower()
            and source_port == request_port
        )
    except (TypeError, ValueError):
        return False


def has_valid_api_key(request: web.Request, *, allow_query: bool = False) -> bool:
    """Validate a Bearer token (or ?key= query param when explicitly allowed for WebSocket)."""
    if not API_KEY:
        return False
    auth_header = request.headers.get("Authorization", "")
    supplied = auth_header.removeprefix("Bearer ") if auth_header.startswith("Bearer ") else ""
    if not supplied and allow_query:
        supplied = request.query.get("key", "")
    return bool(supplied) and hmac.compare_digest(supplied, API_KEY)


def is_request_authenticated(request: web.Request, *, allow_query: bool = False) -> bool:
    """Check whether *request* passes strict same-origin (loopback only) or Bearer API key auth.

    If an Origin header is present, ONLY Origin is checked (never falling back to Referer).
    """
    if has_valid_api_key(request, allow_query=allow_query):
        return True
    if REQUIRE_API_KEY:
        return False
    origin = request.headers.get("Origin")
    if origin is not None:
        return is_same_origin(request, origin)
    referer = request.headers.get("Referer", "")
    return is_same_origin(request, referer)


def _is_public_get_api(path: str) -> bool:
    if path in PUBLIC_GET_API_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_GET_API_PREFIXES)


def _requires_auth(request: web.Request) -> bool:
    path = request.path
    if request.method in MUTATING_METHODS:
        return path == "/notify" or path.startswith("/api/")
    if request.method == "GET" and path.startswith("/api/"):
        return not _is_public_get_api(path)
    return False


@web.middleware
async def auth_middleware(request: web.Request, handler):
    """Default-deny auth middleware for /notify and /api/* across all mutating & private routes."""
    if _requires_auth(request) and not is_request_authenticated(request, allow_query=False):
        log.warning("Unauthorized %s to %s", request.method, request.path)
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


def make_stream_mode_guard_middleware(enable_settings: bool):
    """Hard-gate /src/settings, /src/panels, and /src/preview static routes in Stream Mode."""

    @web.middleware
    async def stream_mode_guard(request: web.Request, handler):
        if not enable_settings:
            path = request.path
            for prefix in STREAM_MODE_BLOCKED_PREFIXES:
                if path == prefix or path.startswith(prefix + "/"):
                    return web.Response(status=404, text="Not Found (Config Mode required: --settings)")
        return await handler(request)

    return stream_mode_guard


@web.middleware
async def no_cache_middleware(request: web.Request, handler):
    """Ensure dynamic responses are never cached while respecting explicit handler cache headers."""
    response = await handler(request)
    if not getattr(response, "prepared", False):
        if request.path.startswith("/src/fonts/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400, immutable")
        elif "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
    return response
