"""Splits extracted text into overlapping passages that end at natural boundaries."""

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass

_HEADING = re.compile(r"^#{1,6}[ \t]", re.MULTILINE)
_BREAKS = ("\n\n", "\n", ". ", " ")  # best first


@dataclass(frozen=True)
class Piece:
    position: int
    page: int | None
    start: int  # text == document[start : start + len(text)]
    text: str

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def split(document: str, kind: str, *, size: int, overlap: int) -> list[Piece]:
    pieces: list[Piece] = []
    for page, start, end in _sections(document, kind, size):
        for left, right in _windows(document, start, end, size, overlap):
            text = document[left:right]
            left += len(text) - len(text.lstrip())
            if text := text.strip():
                pieces.append(Piece(len(pieces), page, left, text))
    return pieces


def _sections(document: str, kind: str, size: int) -> Iterator[tuple[int | None, int, int]]:
    """Regions that no passage crosses.

    PDF pages, so that each passage has one page number, and Markdown headings. Starting afresh
    there also means an edit leaves the passages of later sections, and their hashes, unchanged.
    """
    start = 0
    if kind == "pdf":
        for number, page in enumerate(document.split("\f"), 1):
            yield number, start, start + len(page)
            start += len(page) + 1
        return
    if kind == "md":
        for heading in _HEADING.finditer(document):
            # Short sections stay with the next one; a lone heading is a useless result.
            if heading.start() - start >= size // 4:
                yield None, start, heading.start()
                start = heading.start()
    yield None, start, len(document)


def _windows(
    document: str, start: int, end: int, size: int, overlap: int
) -> Iterator[tuple[int, int]]:
    while end - start > size:
        cut = _cut(document, start + size // 2, start + size)
        yield start, cut
        # Always advances: the cut is past start + size / 2, and overlap is below size / 2.
        start = cut - overlap
        if overlap and (space := document.find(" ", start, cut)) != -1:
            start = space + 1  # begin the overlap at a whole word
    yield start, end


def _cut(document: str, low: int, high: int) -> int:
    for separator in _BREAKS:
        found = document.rfind(separator, low, high)
        if found != -1:
            return found + len(separator)
    return high
