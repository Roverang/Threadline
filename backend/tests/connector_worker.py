"""The real worker, with a stand-in Google Drive that asks it to slow down once."""

import httpx

from app import connectors
from app.worker import celery_app
from tests.fakes import FakeDrive, reply

app = celery_app
drive = FakeDrive()
drive.add("f1", "Plan", "The Kestrel company will be acquired.")
drive.fail(r"/files$", reply({}, 429, headers={"Retry-After": "1"}))
connectors.transport = httpx.MockTransport(drive)
