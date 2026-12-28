"""Citation checking and context limits; no database or model is involved."""

from uuid import uuid4

import pytest

from app import answers
from app.answers import estimate_tokens, fit_budget, fit_history, locate, verify
from app.config import get_settings
from app.generation import Draft, Turn
from app.search import Hit

LEAVE = "Employees receive 25 days of paid annual leave. Unused days expire in March."
REFUND = "Refunds are issued within 1.5 weeks of a return."


def hit(text, filename="a.txt", page=None):
    return Hit(uuid4(), filename, page, 0, text, 0.9)


def drafted(*statements, answerable=True):
    return Draft.model_validate(
        {
            "answerable": answerable,
            "statements": [
                {"text": text, "citations": [{"source": s, "quote": q} for s, q in citations]}
                for text, citations in statements
            ],
        }
    )


HITS = [hit(LEAVE, "leave.pdf", 3), hit(REFUND, "refunds.txt")]


def test_confirmed_citations_point_to_the_real_document():
    answer = verify(drafted(("You get 25 days.", [(1, "25 days of paid annual leave")])), HITS)
    assert [statement.text for statement in answer.statements] == ["You get 25 days."]
    (citation,) = answer.citations
    assert (citation.document_id, citation.filename, citation.page) == (
        HITS[0].document_id,
        "leave.pdf",
        3,
    )
    assert citation.quote == "25 days of paid annual leave"
    assert citation.quote in citation.excerpt
    assert answer.omitted == 0


@pytest.mark.parametrize(
    "citations",
    [
        [],
        [(0, "25 days of paid annual leave")],
        [(-1, "Refunds are issued within")],
        [(3, "25 days of paid annual leave")],
        [(2, "25 days of paid annual leave")],  # real quote, wrong source
        [(1, "30 days of paid annual leave")],  # altered number
        [(1, "Employees may work from home")],  # invented
        [(1, "days")],  # too short to prove anything
        [(1, "")],
    ],
)
def test_statements_without_a_confirmed_citation_are_dropped(citations):
    good = ("Refunds take 1.5 weeks.", [(2, "within 1.5 weeks of a return")])
    answer = verify(drafted(("Unsupported.", citations), good), HITS)
    assert [statement.text for statement in answer.statements] == ["Refunds take 1.5 weeks."]
    assert answer.statements[0].citations == [1]
    assert answer.omitted == 1
    assert verify(drafted(("Unsupported.", citations)), HITS).statements == []


def test_bad_citations_are_removed_from_an_otherwise_supported_statement():
    mixed = ("Both.", [(9, "nothing here"), (1, "Unused days expire"), (1, "unused DAYS expire")])
    answer = verify(drafted(mixed), HITS)
    assert answer.statements[0].citations == [1]
    assert len(answer.citations) == 1


def test_unanswerable_drafts_have_no_statements():
    statement = ("You get 25 days.", [(1, "25 days of paid annual leave")])
    assert verify(drafted(statement, answerable=False), HITS) == answers.Answer()


@pytest.mark.parametrize(
    ("quote", "text"),
    [
        ("the computer department", "Ask the compu-\nter   department."),
        ("“Paid” leave policy", 'Our "paid" leave\npolicy'),
        ("PAID LEAVE POLICY", "paid leave policy"),
        ("年次有給休暇は二十五日", "年次有給休暇は、二十五日です。"),
        ("financial office", "the ﬁnancial oﬃce"),  # typographic ligatures from PDFs
    ],
)
def test_quotes_survive_layout_differences(quote, text):
    assert locate(quote, text) is not None


def test_decimal_points_are_significant():
    assert locate("within 15 weeks of a return", REFUND) is None
    assert locate("within 1.5 weeks of a return", REFUND) is not None


def test_excerpts_are_cut_at_words_around_the_quote():
    text = "before " * 60 + "The exact quoted words. " + "after " * 60
    (citation,) = verify(drafted(("X", [(1, "The exact quoted words")])), [hit(text)]).citations
    assert citation.quote == "The exact quoted words"
    assert citation.excerpt.startswith("…before ")
    assert citation.excerpt.endswith(" after…")
    assert len(citation.excerpt) < 300


def test_context_budget_keeps_the_best_passages_that_fit():
    hits = [hit("a" * 300), hit("b" * 3000), hit("a" * 300), hit("c" * 300)]
    kept = fit_budget(hits, 400)
    assert [found.text[0] for found in kept] == ["a", "c"]  # too long and repeated are skipped
    assert sum(estimate_tokens(found.text) for found in kept) <= 400
    assert fit_budget(hits, 10) == []


def test_token_estimate_is_cautious():
    assert estimate_tokens("word " * 100) >= 100
    assert estimate_tokens("字" * 100) >= 100


def test_history_keeps_only_recent_turns(monkeypatch):
    monkeypatch.setattr(get_settings(), "answer_context_tokens", 1000)
    turns = [Turn(f"question {n}", "x" * 300) for n in range(5)]
    assert fit_history(turns) == turns[-2:]
    assert fit_history([Turn("q", "x" * 8000)]) == []
