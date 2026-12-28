import os
from uuid import uuid4

import pytest
import redis

from app import limits
from app.limits import LocalLimiter, RedisLimiter


@pytest.fixture(params=["local", "redis"])
def limiter(request, monkeypatch):
    monkeypatch.setattr(limits.time, "time", lambda: clock[0])
    clock[0] = 1_800_000_000.0  # the start of a minute
    if request.param == "local":
        return LocalLimiter()
    if "TEST_REDIS_URL" not in os.environ:
        pytest.skip("needs TEST_REDIS_URL")
    return RedisLimiter(os.environ["TEST_REDIS_URL"])


clock = [0.0]


def test_limits_each_user_and_window(limiter):
    ada, bob = f"test:{uuid4()}", f"test:{uuid4()}"
    rules = {60: 2, 86400: 3}
    assert [limiter.hit(ada, rules) for _ in range(2)] == [0, 0]
    clock[0] += 10
    assert limiter.hit(ada, rules) == 50
    assert limiter.hit(bob, rules) == 0

    clock[0] += 50  # a new minute; the refused attempt above did not use up the day
    assert limiter.hit(ada, rules) == 0
    assert limiter.hit(ada, rules) > 60


def test_unreachable_redis_is_an_error():
    with pytest.raises(redis.RedisError):
        RedisLimiter("redis://localhost:1/0").hit("x", {60: 1})
