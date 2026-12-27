import io
import zipfile

import pytest

from app import extraction
from app.extraction import ExtractionError, InvalidFile, clean_filename, detect_kind, extract
from tests import files


def test_pdf_pages_are_separated():
    pages = extract("pdf", io.BytesIO(files.pdf("First page", "Second page"))).split("\f")
    assert [page.strip() for page in pages] == ["First page", "Second page"]


def test_docx_keeps_tables_in_reading_order():
    data = files.word("Budget", table=[["Item", "Cost"], ["Rent", "100"]])
    assert extract("docx", io.BytesIO(data)).strip() == "Budget\nItem\tCost\nRent\t100"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_text_encodings(encoding):
    assert extract("txt", io.BytesIO("naïve 文字".encode(encoding))) == "naïve 文字"


@pytest.mark.parametrize(
    ("kind", "data", "message"),
    [
        ("pdf", files.pdf(""), "Scanned"),
        ("pdf", files.pdf("secret", password="pw"), "password protected"),
        ("pdf", b"%PDF-1.7\nnot really", "damaged"),
        ("txt", b" \n\t ", "No text"),
    ],
)
def test_unreadable_files_explain_why(kind, data, message):
    with pytest.raises(ExtractionError, match=message):
        extract(kind, io.BytesIO(data))


def test_text_postgres_cannot_store_is_cleaned(monkeypatch):
    monkeypatch.setattr(extraction, "_pdf_text", lambda file: "a\x00b\ud800c")
    assert extract("pdf", io.BytesIO()) == "ab?c"


def test_text_length_is_limited(monkeypatch):
    monkeypatch.setattr(extraction, "MAX_CHARACTERS", 10)
    for kind, data in (("txt", b"x" * 11), ("pdf", files.pdf("x" * 11))):
        with pytest.raises(ExtractionError, match="too much text"):
            extract(kind, io.BytesIO(data))


def _zip(**entries: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.exe", b"MZ"),
        ("no-extension", b"text"),
        ("a.pdf", b"plain text"),
        ("a.docx", b"plain text"),
        ("a.docx", _zip(**{"other.xml": b"x"})),
        ("a.txt", b"\x89PNG\r\n\x1a\n\x00\x00"),
        ("a.md", b"has a \x00 in it"),
    ],
)
def test_content_must_match_the_extension(name, data):
    with pytest.raises(InvalidFile):
        detect_kind(name, io.BytesIO(data))


def test_docx_bombs_are_refused(monkeypatch):
    monkeypatch.setattr(extraction, "MAX_DOCX_BYTES", 100_000)
    bomb = _zip(**{"[Content_Types].xml": b"", "word/document.xml": b"0" * 200_000})
    assert len(bomb) < 1000
    with pytest.raises(InvalidFile, match="too large"):
        detect_kind("a.docx", io.BytesIO(bomb))


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\ada\\plan.md", "plan.md"),
        ("a\x00b\n.txt", "ab.txt"),
        ("  résumé.pdf ", "résumé.pdf"),
    ],
)
def test_filenames_are_reduced_to_a_base_name(raw, cleaned):
    assert clean_filename(raw) == cleaned


@pytest.mark.parametrize("raw", ["", "..", "folder/", "\x00", "a" * 256 + ".txt"])
def test_unusable_filenames(raw):
    with pytest.raises(InvalidFile):
        clean_filename(raw)
