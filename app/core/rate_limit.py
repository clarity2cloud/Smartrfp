"""
Rate limiter stub — rate limiting has been disabled.

This module is kept for backward compatibility. All rate limiting
is now a no-op.
"""

from typing import Callable, Optional


# Stub classes and functions for backward compatibility
class RateLimitExceeded(Exception):
    """DEPRECATED: Rate limiting is disabled."""
    pass


class SlowAPIMiddleware:
    """DEPRECATED: Rate limiting is disabled."""
    pass


def _rate_limit_exceeded_handler(request, exc):
    """DEPRECATED: Rate limiting is disabled."""
    pass


limiter: Optional[object] = None
slowapi_available = False


def rate_limit(rule: str) -> Callable:
    """
    DEPRECATED: No-op decorator (rate limiting disabled).

    Decorator factory: applies @limiter.limit(rule) when slowapi is
    installed, otherwise a no-op so routes work without it.
    """
    def _noop(func: Callable) -> Callable:
        return func

    return _noop
