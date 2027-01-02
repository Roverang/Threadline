"""Rate limits: on metered provider calls, and on guessing passwords and sending email."""

import math
import threading
import time
from functools import lru_cache
from typing import Protocol

import redis

from app.config import get_settings


class Limiter(Protocol):
    def hit(self, name: str, limits: dict[int, int]) -> int:
        """Count one use of `name` under {window in seconds: maximum uses}.

        Returns 0 if allowed, otherwise the seconds to wait. Refused uses are not counted.
        """
        ...


def _keys(name: str, limits: dict[int, int], now: float) -> list[str]:
    return [f"limit:{name}:{window}:{int(now // window)}" for window in limits]


def _wait(window: int, now: float) -> int:
    return math.ceil(window - now % window)


class RedisLimiter:
    # One script, so that simultaneous requests cannot both take the last use.
    _SCRIPT = """
    for i, key in ipairs(KEYS) do
        if tonumber(redis.call('GET', key) or '0') >= tonumber(ARGV[2 * i]) then return i end
    end
    for i, key in ipairs(KEYS) do
        redis.call('INCR', key)
        redis.call('EXPIRE', key, ARGV[2 * i - 1])
    end
    return 0
    """

    def __init__(self, url: str) -> None:
        self._redis = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)

    def hit(self, name: str, limits: dict[int, int]) -> int:
        now = time.time()
        keys = _keys(name, limits, now)
        arguments = [value for limit in limits.items() for value in limit]
        exceeded = self._redis.eval(self._SCRIPT, len(keys), *keys, *arguments)
        return _wait(list(limits)[exceeded - 1], now) if exceeded else 0


class LocalLimiter:
    """For development without Redis: counts within this process only."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def hit(self, name: str, limits: dict[int, int]) -> int:
        now = time.time()
        keys = _keys(name, limits, now)
        with self._lock:
            for key, (window, maximum) in zip(keys, limits.items(), strict=True):
                if self._counts.get(key, 0) >= maximum:
                    return _wait(window, now)
            for key in keys:
                self._counts[key] = self._counts.get(key, 0) + 1
        return 0


@lru_cache
def get_limiter() -> Limiter:
    settings = get_settings()
    if settings.tasks_eager or not settings.redis_url:
        return LocalLimiter()
    return RedisLimiter(settings.redis_url)


def for_answers(subject: str) -> int:
    settings = get_settings()
    limits = {60: settings.answers_per_minute, 86400: settings.answers_per_day}
    return get_limiter().hit(f"answers:{subject}", limits) or _shared(
        "answers", settings.demo_answers_per_day
    )


def for_searches(subject: str) -> int:
    settings = get_settings()
    limits = {60: settings.searches_per_minute}
    return get_limiter().hit(f"searches:{subject}", limits) or _shared(
        "searches", settings.demo_searches_per_day
    )


def for_sign_in(account: str, network: str) -> int:
    """Narrowest first, so one network cannot use up an account's allowance for everyone."""
    settings = get_settings()
    limiter = get_limiter()
    return (
        limiter.hit(f"login-network:{network}", {900: settings.logins_per_network})
        or limiter.hit(f"login:{account}:{network}", {900: settings.logins_per_account_and_network})
        or limiter.hit(f"login-account:{account}", {3600: settings.logins_per_account_per_hour})
    )


def for_registration(network: str) -> int:
    return get_limiter().hit(f"register:{network}", {3600: get_settings().registrations_per_hour})


def for_reset_request(account: str, network: str) -> int:
    """Applies alike to known and unknown addresses, so a refusal reveals nothing."""
    limiter = get_limiter()
    return limiter.hit(f"forgot-network:{network}", {3600: 20}) or limiter.hit(
        f"forgot:{account}", {3600: 3}
    )


def for_reset(network: str) -> int:
    return get_limiter().hit(f"reset:{network}", {3600: 20})


def for_verification_email(user_id: str) -> int:
    return get_limiter().hit(f"verification:{user_id}", {3600: 3})


def for_invitations(user_id: str) -> int:
    return get_limiter().hit(f"invitations:{user_id}", {3600: 30})


def for_invitation_preview(network: str) -> int:
    return get_limiter().hit(f"invitation-preview:{network}", {3600: 60})


def for_connector(user_id: str) -> int:
    return get_limiter().hit(f"connector:{user_id}", {3600: 60})


def for_requests(subject: str) -> int:
    return get_limiter().hit(f"requests:{subject}", {60: get_settings().demo_requests_per_minute})


def _shared(name: str, per_day: int) -> int:
    """Addresses are cheap to come by, so a demonstration also has a limit for everyone."""
    return (
        get_limiter().hit(f"{name}:everyone", {86400: per_day}) if get_settings().demo_mode else 0
    )
