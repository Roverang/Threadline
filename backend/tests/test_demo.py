"""The public demonstration: what it offers, and everything it must refuse."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import demo, limits, storage
from app.config import Settings, get_settings
from app.limits import LocalLimiter
from app.main import app
from app.models import AuthSession, Document, User

WORKSPACE = f"/api/v1/workspaces/{demo.WORKSPACE_ID}"


@pytest.fixture
def settings(monkeypatch):
    current = get_settings()
    monkeypatch.setattr(current, "demo_mode", True)
    monkeypatch.setattr(current, "client_ip_header", "x-client")
    limiter = LocalLimiter()
    monkeypatch.setattr(limits, "get_limiter", lambda: limiter)
    monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_000.0)
    storage.get_storage.cache_clear()
    yield current
    storage.get_storage.cache_clear()


@pytest.fixture
def visitor(settings, db, make_client):
    demo.seed(db)
    client = make_client()
    response = client.post("/api/v1/auth/refresh")
    assert response.status_code == 200, response.text
    assert response.json()["demo"] is True
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
    return client


def test_visitors_can_look_search_ask_and_open_files(visitor, db):
    assert [w["id"] for w in visitor.get("/api/v1/workspaces").json()] == [str(demo.WORKSPACE_ID)]
    page = visitor.get(f"{WORKSPACE}/documents").json()
    assert page["total"] == len(list(demo.FILES.iterdir()))
    assert all(item["status"] == "ready" for item in page["items"])
    assert not any(item["can_delete"] or item["can_retry"] for item in page["items"])

    query = "paid vacation per calendar year"
    hits = visitor.post(f"{WORKSPACE}/search", json={"query": query}).json()["results"]
    assert (hits[0]["filename"], hits[0]["page"]) == ("Employee Handbook.pdf", 2)
    answer = visitor.post(f"{WORKSPACE}/answers", json={"question": query}).json()
    document_id = answer["citations"][0]["document_id"]
    file = visitor.get(f"{WORKSPACE}/documents/{document_id}/file")
    assert file.content == (demo.FILES / "Employee Handbook.pdf").read_bytes()
    assert db.scalar(select(func.count()).select_from(AuthSession)) == 0


def test_every_route_not_listed_is_refused(visitor, db):
    """Goes through all routes, so one added later is covered as well."""
    refused = 0
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            if (method.upper(), path.removeprefix("/api/v1")) in demo.ALLOWED:
                continue
            url = path.replace("{workspace_id}", str(demo.WORKSPACE_ID))
            url = url.replace("{document_id}", str(db.scalar(select(Document.id))))
            response = visitor.request(method, url, json={}, params={"filename": "a.txt"})
            assert response.status_code == 403, (method, path, response.text)
            refused += 1
    assert refused >= 9
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_allow_list_names_real_routes(settings):
    documented = {
        (method.upper(), path.removeprefix("/api/v1"))
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }
    assert documented >= demo.ALLOWED


def test_guard_needs_no_database_to_decide(settings):
    client = TestClient(app)
    assert client.get("/api/v1/health/live").status_code == 200
    assert client.get("/api/v1/workspaces").status_code == 401  # let through to authentication
    assert client.post("/api/v1/auth/register", json={}).status_code == 403


def test_other_workspaces_are_out_of_reach(visitor):
    other = "/api/v1/workspaces/00000000-0000-4000-8000-000000000000"
    assert visitor.get(f"{other}/documents").status_code == 404
    assert visitor.post(f"{other}/search", json={"query": "x"}).status_code == 404
    assert visitor.post(f"{other}/answers", json={"question": "x"}).status_code == 404


def ask(client, address):
    return client.post(
        f"{WORKSPACE}/answers", json={"question": "zzz"}, headers={"x-client": address}
    ).status_code


def test_limits_apply_per_network_and_to_everyone(visitor, settings, monkeypatch):
    monkeypatch.setattr(settings, "answers_per_minute", 2)
    monkeypatch.setattr(settings, "demo_answers_per_day", 5)
    assert [ask(visitor, "203.0.113.1") for _ in range(3)] == [200, 200, 429]
    assert ask(visitor, "203.0.113.2") == 200
    # Addresses of one IPv6 network count together, and nonsense counts as one visitor.
    assert [ask(visitor, f"2001:db8:1:1::{n}") for n in range(3)] == [200, 200, 429]
    assert ask(visitor, "203.0.113.3") == 429  # everyone's five are used up


def test_unidentified_visitors_share_one_allowance(visitor, settings, monkeypatch):
    monkeypatch.setattr(settings, "answers_per_minute", 1)
    assert [ask(visitor, "nonsense"), ask(visitor, "")] == [200, 429]


def test_requests_of_any_kind_are_limited(visitor, settings, monkeypatch):
    monkeypatch.setattr(settings, "demo_requests_per_minute", 2)
    headers = {"x-client": "203.0.113.9"}
    codes = [visitor.post("/api/v1/auth/refresh", headers=headers).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert visitor.get("/api/v1/health/live", headers=headers).status_code == 200


def test_seeding_again_changes_nothing_and_repairs_edits(visitor, db):
    before = set(db.scalars(select(Document.id)))
    document = db.scalar(select(Document))
    document.content_hash = "0" * 64
    db.commit()
    demo.seed(db)
    assert set(db.scalars(select(Document.id))) == before
    assert "0" * 64 not in set(db.scalars(select(Document.content_hash)))


def test_seeding_refuses_a_database_with_real_accounts(settings, db):
    db.add(User(email="real@example.com", name="Real"))
    db.commit()
    with pytest.raises(RuntimeError, match="other accounts"):
        demo.seed(db)


def test_unseeded_demonstration_says_so(settings, make_client):
    assert make_client().post("/api/v1/auth/refresh").status_code == 503


def test_demo_needs_shared_limits():
    with pytest.raises(ValueError, match="DEMO_MODE needs"):
        Settings(demo_mode=True, tasks_eager=True)
