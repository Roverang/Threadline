"""File type checks at upload time, and text extraction in the worker."""

import codecs
import logging
import unicodedata
import zipfile
from pathlib import PurePosixPath
from typing import BinaryIO

from celery.exceptions import SoftTimeLimitExceeded

logger = logging.getLogger(__name__)

KINDS = {".pdf": "pdf", ".docx": "docx", ".md": "md", ".markdown": "md", ".txt": "txt"}

MAX_CHARACTERS = 5_000_000
# A small .docx can unpack to gigabytes, so the unpacked size is limited before parsing.
MAX_DOCX_BYTES = 100 * 1024 * 1024
MAX_DOCX_ENTRIES = 5_000


class InvalidFile(Exception):
    """The upload is not an acceptable file. The message is shown to the user."""


class ExtractionError(Exception):
    """The file can never be processed, so retrying is pointless. Shown to the user."""


def clean_filename(raw: str) -> str:
    """Reduce a client-supplied name to a displayable base name."""
    name = unicodedata.normalize("NFC", raw).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(character for character in name if character.isprintable()).strip()
    if not name.strip("."):
        raise InvalidFile("The file needs a name.")
    if len(name) > 255:
        raise InvalidFile("The file name is longer than 255 characters.")
    return name


def detect_kind(filename: str, file: BinaryIO) -> str:
    """Return the document kind, checking that the content matches the extension."""
    kind = KINDS.get(PurePosixPath(filename).suffix.lower())
    if kind is None:
        raise InvalidFile("Unsupported file type. Upload a PDF, DOCX, Markdown or text file.")
    file.seek(0)
    if kind == "pdf":
        if b"%PDF-" not in file.read(1024):
            raise InvalidFile("This file is not a valid PDF.")
    elif kind == "docx":
        _check_docx(file)
    else:
        _decode(file)
    file.seek(0)
    return kind


def _check_docx(file: BinaryIO) -> None:
    try:
        with zipfile.ZipFile(file) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError):
        raise InvalidFile("This file is not a valid DOCX document.") from None
    if not {"[Content_Types].xml", "word/document.xml"} <= {entry.filename for entry in entries}:
        raise InvalidFile("This file is not a valid DOCX document.")
    if (
        len(entries) > MAX_DOCX_ENTRIES
        or sum(entry.file_size for entry in entries) > MAX_DOCX_BYTES
    ):
        raise InvalidFile("This DOCX document is too large once unpacked.")


def _decode(file: BinaryIO) -> str:
    data = file.read()
    encoding = (
        "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    )
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        raise InvalidFile("Text files must be saved as UTF-8.") from None
    if "\x00" in text:
        raise InvalidFile("This file contains binary data, not text.")
    return text


def _pdf_text(file: BinaryIO) -> str:
    from pypdf import PdfReader

    reader = PdfReader(file)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ExtractionError("This PDF is password protected.")
    pages = []
    size = 0
    for page in reader.pages:
        text = page.extract_text().replace("\f", "\n")
        size += len(text)
        if size > MAX_CHARACTERS:
            break  # extract() reports the limit
        pages.append(text)
    else:
        return "\f".join(pages)
    raise ExtractionError("This document contains too much text.")


def _docx_text(file: BinaryIO) -> str:
    from docx import Document
    from docx.table import Table

    def blocks(container):
        for block in container.iter_inner_content():
            if isinstance(block, Table):
                for row in block.rows:
                    # A merged cell is returned once per column it spans.
                    cells = {id(cell._tc): cell for cell in row.cells}
                    yield "\t".join(" ".join(blocks(cell)) for cell in cells.values())
            else:
                yield block.text

    return "\n".join(blocks(Document(file)))


def extract(kind: str, file: BinaryIO) -> str:
    try:
        if kind == "pdf":
            text = _pdf_text(file)
        elif kind == "docx":
            text = _docx_text(file)
        else:
            text = _decode(file)
    except (ExtractionError, SoftTimeLimitExceeded, MemoryError):
        raise
    except Exception as error:
        # Parsers raise almost anything on malformed input.
        logger.warning("Could not parse %s file", kind, exc_info=True)
        raise ExtractionError("This file is damaged and could not be read.") from error

    # PostgreSQL text cannot hold NUL or unpaired surrogates, and PDFs produce both.
    text = text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if len(text) > MAX_CHARACTERS:
        raise ExtractionError("This document contains too much text.")
    if not text.strip():
        hint = " Scanned documents are not supported yet." if kind == "pdf" else ""
        raise ExtractionError(f"No text was found in this document.{hint}")
    return text
