"""Bridge core: broadcaster, adapter manager, and security middleware."""

from core.adapter_manager import AdapterManager, watch
from core.broadcaster import Broadcaster
from core.security import (
    API_KEY,
    auth_middleware,
    get_api_key,
    is_request_authenticated,
    make_stream_mode_guard_middleware,
    mask_secret,
    no_cache_middleware,
    set_api_key,
)

__all__ = [
    "Broadcaster",
    "AdapterManager",
    "watch",
    "API_KEY",
    "auth_middleware",
    "no_cache_middleware",
    "make_stream_mode_guard_middleware",
    "is_request_authenticated",
    "mask_secret",
    "set_api_key",
    "get_api_key",
]
