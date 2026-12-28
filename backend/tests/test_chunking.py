import random

import pytest

from app.chunking import split


def sentences(count, seed=0):
    rng = random.Random(seed)  # noqa: S311
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    return " ".join(" ".join(rng.choices(words, k=8)) + "." for _ in range(count))


def texts(pieces):
    return [piece.text for piece in pieces]


@pytest.mark.parametrize("overlap", [0, 50, 199])
@pytest.mark.parametrize(
    "document",
    [sentences(80), "\n\n".join(sentences(4, seed) for seed in range(20)), "x" * 3000, "字" * 3000],
)
def test_nothing_is_lost_and_sizes_are_bounded(document, overlap):
    pieces = split(document, "txt", size=400, overlap=overlap)
    covered = 0
    for number, piece in enumerate(pieces):
        end = piece.start + len(piece.text)
        assert piece.position == number
        assert document[piece.start : end] == piece.text
        assert len(piece.text) <= 400
        assert document[covered : piece.start].strip() == ""
        assert end > covered
        covered = end
    assert document[covered:].strip() == ""


def test_neighbours_overlap_at_whole_words():
    document = sentences(80)
    pieces = split(document, "txt", size=400, overlap=100)
    for left, right in zip(pieces, pieces[1:], strict=False):
        shared = left.start + len(left.text) - right.start
        assert 0 < shared <= 100
        assert document[right.start - 1].isspace()


def test_paragraphs_are_preferred_as_boundaries():
    first, second = "a" * 250, "b" * 250
    assert texts(split(f"{first}\n\n{second}", "txt", size=400, overlap=0)) == [first, second]


def test_pdf_passages_stay_on_one_page():
    pieces = split("one\f\fthree " + "x" * 500, "pdf", size=400, overlap=0)
    assert [piece.page for piece in pieces] == [1, 3, 3]
    assert split("a\fb", "txt", size=400, overlap=0)[0].page is None


def test_markdown_starts_passages_at_headings_unless_tiny():
    body = "word " * 30
    document = f"# Title\n\n## One\n{body}\n## Two\n{body}\n#hashtag"
    first, second = texts(split(document, "md", size=400, overlap=0))
    assert first.startswith("# Title\n\n## One")
    assert second.startswith("## Two")
    assert second.endswith("#hashtag")


def test_an_edit_leaves_other_sections_unchanged():
    def hashes(first_section):
        document = "\n".join([first_section, *(f"# S{n}\n{sentences(12, n)}" for n in range(5))])
        return {piece.content_hash for piece in split(document, "md", size=400, overlap=50)}

    before, after = hashes(sentences(10, 98)), hashes("Changed. " + sentences(10, 99))
    assert len(before & after) >= 5
    assert before != after


@pytest.mark.parametrize("document", ["", " \n\n ", "\f\f"])
def test_blank_documents_have_no_passages(document):
    assert split(document, "pdf", size=400, overlap=50) == []
