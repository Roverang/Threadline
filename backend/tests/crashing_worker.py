"""The real worker, except that it is killed once: while reading, or after CRASH_AFTER batches."""

import os
import signal
from pathlib import Path

from app import ingestion
from app.worker import celery_app

app = celery_app
marker = Path(os.environ["CRASH_MARKER"])
batches = int(os.environ.get("CRASH_AFTER", "0"))
real_extract, real_index = ingestion.extract, ingestion.index


def die_once():
    if not marker.exists():
        marker.touch()
        os.kill(os.getpid(), signal.SIGKILL)


def extract(kind, file):
    if batches == 0:
        die_once()
    return real_extract(kind, file)


def index(*args, **kwargs):
    for number, _ in enumerate(real_index(*args, **kwargs), 1):
        if number == batches:
            die_once()
        yield


ingestion.extract, ingestion.index = extract, index
