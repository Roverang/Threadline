"""The real worker, except that it is killed the first time it reads a document."""

import os
import signal
from pathlib import Path

from app import ingestion
from app.worker import celery_app

app = celery_app
marker = Path(os.environ["CRASH_MARKER"])
real_extract = ingestion.extract


def extract(kind, file):
    if not marker.exists():
        marker.touch()
        os.kill(os.getpid(), signal.SIGKILL)
    return real_extract(kind, file)


ingestion.extract = extract
