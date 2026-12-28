"""Where uploaded files live: a local directory in development, an S3 bucket in production."""

import os
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import uuid4

from app.config import get_settings


class StorageError(Exception):
    """The file could not be read, written or deleted. Usually worth retrying."""


class Storage(Protocol):
    def put(self, key: str, file: BinaryIO) -> None: ...

    def open(self, key: str) -> BinaryIO:
        """Return a seekable file that the caller must close."""
        ...

    def delete(self, key: str) -> None:
        """Remove the file. Succeeds if it is already gone."""
        ...


def temporary_file() -> BinaryIO:
    """A seekable scratch file, held in memory while small and removed when closed."""
    directory = get_settings().temp_dir
    if directory:
        directory.mkdir(parents=True, exist_ok=True)
    return tempfile.SpooledTemporaryFile(max_size=1024 * 1024, dir=directory)


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if self._root not in path.parents:
            raise ValueError("storage key escapes the storage directory")
        return path

    def put(self, key: str, file: BinaryIO) -> None:
        path = self._path(key)
        partial = path.with_name(f"{path.name}.{uuid4().hex}.partial")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with partial.open("wb") as target:
                shutil.copyfileobj(file, target)
            os.replace(partial, path)  # readers never see a half-written file
        except OSError as error:
            partial.unlink(missing_ok=True)
            raise StorageError("could not store file") from error

    def open(self, key: str) -> BinaryIO:
        try:
            return self._path(key).open("rb")
        except OSError as error:
            raise StorageError("could not read file") from error

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as error:
            raise StorageError("could not delete file") from error


class S3Storage:
    def __init__(self, client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def put(self, key: str, file: BinaryIO) -> None:
        with _s3_errors("store"):
            self._client.put_object(Bucket=self._bucket, Key=key, Body=file)

    def open(self, key: str) -> BinaryIO:
        copy = temporary_file()
        try:
            with _s3_errors("read"):
                body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"]
                shutil.copyfileobj(body, copy)
        except StorageError:
            copy.close()
            raise
        copy.seek(0)
        return copy

    def delete(self, key: str) -> None:
        with _s3_errors("delete"):
            self._client.delete_object(Bucket=self._bucket, Key=key)


class _s3_errors:  # noqa: N801
    def __init__(self, action: str) -> None:
        self._action = action

    def __enter__(self) -> None: ...

    def __exit__(self, _type, error, _traceback) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        if isinstance(error, BotoCoreError | ClientError):
            raise StorageError(f"could not {self._action} file") from error


@lru_cache
def get_storage() -> Storage:
    settings = get_settings()
    if settings.demo_mode:
        from app.demo import DemoStorage

        return DemoStorage()
    if settings.storage_backend == "local":
        return LocalStorage(settings.storage_dir)

    import boto3  # slow to import, and unused in local development

    secret = settings.s3_secret_access_key
    client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
    )
    return S3Storage(client, settings.s3_bucket)
