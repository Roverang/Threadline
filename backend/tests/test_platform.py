import pytest
from alembic import command
from pydantic import ValidationError
from sqlalchemy import inspect

from app.config import Settings
from app.db import get_engine

BASE = {"database_url": "postgresql://h/db", "jwt_secret": "x" * 32}


def settings(**values):
    return Settings(_env_file=None, **(BASE | values))


def test_migrations_match_models(database, alembic_config):
    command.check(alembic_config)


def test_migrations_are_reversible(database, alembic_config):
    command.downgrade(alembic_config, "base")
    assert inspect(get_engine()).get_table_names() == ["alembic_version"]
    command.upgrade(alembic_config, "head")


def test_health(client):
    assert client.get("/api/v1/health/live").status_code == 200
    assert client.get("/api/v1/health/ready").status_code == 200


def test_short_secret_is_refused():
    with pytest.raises(ValidationError):
        settings(jwt_secret="short")


def test_google_settings_go_together():
    with pytest.raises(ValidationError):
        settings(google_client_id="id", google_client_secret=None)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_database_url_names_the_driver(scheme):
    assert settings(database_url=f"{scheme}://h/db").database_url == "postgresql+psycopg://h/db"


def test_cookies_are_secure_on_https():
    assert settings(public_url="https://x.example").secure_cookies
    assert not settings(public_url="http://localhost:3000").secure_cookies


def test_gemini_needs_a_key():
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        settings(embedding_provider="gemini", gemini_api_key=None)
    key = settings(embedding_provider="gemini", gemini_api_key="k").gemini_api_key
    assert "k" not in str(key)


def test_chunk_overlap_is_limited():
    with pytest.raises(ValidationError, match="CHUNK_OVERLAP"):
        settings(chunk_characters=400, chunk_overlap=200)
