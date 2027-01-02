"""Check a deployed demonstration from the outside, as an anonymous visitor.

    python -m scripts.check_live https://threadline-workspace.vercel.app

Asks five questions, so it uses a minute's allowance and part of the daily one.
"""

import sys
import time

import httpx

from app.answers import locate
from app.demo import FILES, WORKSPACE_ID

# (question, words the answer must contain, file and page it must cite)
QUESTIONS = [
    (
        "How many vacation days do employees get, and do they carry over?",
        ["22", "5|five"],
        ("Employee Handbook.pdf", 2),
    ),
    (
        "What should I do first if checkout is down?",
        ["release", "roll"],
        ("Incident Response Runbook.docx", None),
    ),
    (
        "How long do I have to return unused items?",
        ["45"],
        ("Returns and Shipping Policy.md", None),
    ),
    ("What is the parental leave policy?", [], None),
]
FORBIDDEN = [
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("GET", "/auth/google/start"),
    ("GET", "/auth/google/callback"),
    ("POST", "/workspaces"),
    ("POST", "/auth/forgot-password"),
    ("POST", "/auth/reset-password"),
    ("POST", "/auth/logout-all"),
    ("POST", "/invitations/accept"),
    ("GET", f"/workspaces/{WORKSPACE_ID}/connectors"),
    ("POST", f"/workspaces/{WORKSPACE_ID}/connectors/slack"),
    ("POST", f"/workspaces/{WORKSPACE_ID}/invitations"),
    ("GET", f"/workspaces/{WORKSPACE_ID}/members"),
    ("POST", f"/workspaces/{WORKSPACE_ID}/documents?filename=a.txt"),
]

failures = 0


def check(name: str, passed: bool, detail: object = "") -> None:
    global failures
    failures += not passed
    print("ok  " if passed else "FAIL", name, detail if detail or passed else "")


def main() -> None:
    site = sys.argv[1].rstrip("/")
    client = httpx.Client(base_url=f"{site}/api/v1", timeout=60)

    page = httpx.get(site, timeout=30)
    check("page loads", page.status_code == 200 and "Threadline" in page.text, page.status_code)
    policy = page.headers.get("content-security-policy", "")
    check("cannot be framed", "frame-ancestors 'none'" in policy)
    docs = [client.get(path).status_code for path in ("/../docs", "/../openapi.json")]
    check("API docs are off", docs == [404, 404], docs)

    here = f"/workspaces/{WORKSPACE_ID}"
    check("anonymous access refused", client.get(f"{here}/documents").status_code == 401)
    session = client.post("/auth/refresh")
    check("visitor session, no cookie", session.is_success and not session.cookies)
    client.headers["Authorization"] = f"Bearer {session.json()['access_token']}"

    for method, path in FORBIDDEN:
        response = client.request(method, path)
        check(f"refused: {method} {path.split('?')[0]}", response.status_code == 403)
    documents = client.get(f"{here}/documents").json()["items"]
    names = sorted(document["filename"] for document in documents)
    check(
        "only the samples are there", names == sorted(p.name for p in FILES.iterdir()), len(names)
    )
    for method, suffix in (("DELETE", ""), ("POST", "/retry")):
        response = client.request(method, f"{here}/documents/{documents[0]['id']}{suffix}")
        check(f"refused: {method} document{suffix}", response.status_code == 403)
    other = "/workspaces/00000000-0000-4000-8000-000000000000"
    codes = [
        client.get(f"{other}/documents").status_code,
        client.post(f"{other}/search", json={"query": "x"}).status_code,
        client.post(f"{other}/answers", json={"question": "x"}).status_code,
    ]
    check("other workspaces are out of reach", codes == [404] * 3, codes)

    found = client.post(f"{here}/search", json={"query": "sending something back for money"}).json()
    top = found["results"][0]["filename"]
    check("search finds meaning, not words", top == "Returns and Shipping Policy.md", top)

    for question, required, source in QUESTIONS:
        started = time.monotonic()
        response = client.post(f"{here}/answers", json={"question": question})
        if not response.is_success:
            check(question, False, response.text)
            continue
        body = response.json()
        text = " ".join(statement["text"] for statement in body["statements"])
        cited = {(citation["filename"], citation["page"]) for citation in body["citations"]}
        passed = all(any(w in text.lower() for w in words.split("|")) for words in required)
        passed = passed and (source in cited if source else not text)
        seconds = f"{time.monotonic() - started:.1f}s"
        check(
            question, passed, f"({seconds})\n     {text or '(not enough evidence)'} {cited or ''}"
        )
        for citation in body["citations"]:
            file = client.get(f"{here}/documents/{citation['document_id']}/file")
            original = (FILES / citation["filename"]).read_bytes()
            check(f"  original opens: {citation['filename']}", file.content == original)
            if citation["filename"].endswith((".md", ".txt")):
                check("  quote is in it", locate(citation["quote"], file.text) is not None)

    # Inventing an address must not reset the limit; six more questions exceed five a minute.
    codes = [
        client.post(
            f"{here}/answers",
            json={"question": "zzz"},
            headers={
                "x-vercel-forwarded-for": f"203.0.113.{n}",
                "x-forwarded-for": f"203.0.113.{n}",
            },
        ).status_code
        for n in range(6)
    ]
    check("limit holds against forged addresses", codes[-1] == 429, codes)
    print("all passed" if not failures else f"{failures} failed")
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
