import pytest

from app import demo, release
from app.config import get_settings


def test_only_production_builds_touch_the_database(monkeypatch):
    monkeypatch.setattr(demo, "main", lambda: pytest.fail("seeded"))
    for environment in ("", "preview", "development"):
        monkeypatch.setenv("VERCEL_ENV", environment)
        release.main()


def test_refuses_anything_but_the_demonstration(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setattr(get_settings(), "demo_mode", False)
    with pytest.raises(SystemExit, match="Only the demonstration"):
        release.main()


def test_migrates_then_seeds(database, monkeypatch):
    seeded = []
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    monkeypatch.setattr(demo, "main", lambda: seeded.append(True))
    release.main()
    assert seeded == [True]
