from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )


def get_db() -> Iterator[Session]:
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


Db = Annotated[Session, Depends(get_db)]


@contextmanager
def exclusive(db: Session, key_id: UUID) -> Iterator[bool]:
    """Try to become the only run working on an id.

    PostgreSQL releases the lock when the connection closes, so a killed worker cannot keep it.
    It belongs to a transaction, not a session, to be safe behind a connection pooler.
    """
    key = int.from_bytes(key_id.bytes[:8], signed=True)
    with db.get_bind().connect() as connection, connection.begin():
        yield connection.scalar(select(func.pg_try_advisory_xact_lock(key)))
