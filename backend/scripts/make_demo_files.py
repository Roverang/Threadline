"""Rebuild the PDF and DOCX samples in app/demo_files.

    python -m scripts.make_demo_files

The files are committed; run this only after changing their text here.
"""

import textwrap

import docx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.demo import FILES

NOTE = "Fernhill Outfitters is a fictional company. This document exists to demonstrate Threadline."

# One entry per page: heading, then paragraphs.
HANDBOOK = [
    (
        "Employee Handbook",
        NOTE,
        "Welcome to Fernhill Outfitters. This handbook explains how we work, what you can expect "
        "from us, and whom to ask when something is unclear.",
        "Office hours are flexible, but everyone is available from 10 a.m. to 3 p.m. Central Time. "
        "Store schedules are published two weeks in advance.",
        "Questions about this handbook go to the People team at people@fernhill.example.",
    ),
    (
        "Time Off",
        "Full-time employees receive 22 days of paid vacation per calendar year. Part-time "
        "employees receive a share in proportion to their hours.",
        "Up to 5 unused vacation days carry over into the next year. They expire on March 31.",
        "Request vacation of more than three days at least two weeks ahead. Your manager answers "
        "within three business days.",
        "Employees receive 10 paid sick days per year. A doctor's note is needed only after three "
        "sick days in a row.",
    ),
    (
        "Remote Work and Equipment",
        "Office employees may work from home up to three days per week. Tuesday is the shared "
        "office day for all teams.",
        "New employees receive a laptop and a one-time home office allowance of $400. Submit "
        "receipts within 60 days of your start date.",
        "Working from another country is limited to 20 days per year and needs approval from the "
        "People team.",
    ),
    (
        "Expenses and Benefits",
        "Submit expenses within 30 days with an itemized receipt. Meals during business travel are "
        "reimbursed up to $65 per day.",
        "Approved expenses are paid with the next payroll, on the 15th or the last business day of "
        "the month.",
        "Employees get 40% off Fernhill products and may borrow demo gear for up to one week.",
        "Each employee has a learning budget of $900 per year for courses, books and conferences.",
    ),
]

RUNBOOK = [
    ("Incident Response Runbook", [NOTE]),
    (
        "Severity levels",
        [
            "SEV1 means customers cannot place orders. SEV2 means a major feature is degraded. "
            "SEV3 is a minor problem with a workaround.",
            "Acknowledge a SEV1 page within 5 minutes and a SEV2 page within 30 minutes. SEV3 "
            "issues wait for the next business day.",
        ],
    ),
    (
        "Roles",
        [
            "The on-call engineer is incident commander until someone else takes over explicitly. "
            "The commander coordinates and does not debug.",
            "The support lead posts customer updates to the status page every 30 minutes during a "
            "SEV1.",
        ],
    ),
    (
        "Checkout outage",
        [
            "First check whether a release went out in the last hour. If so, roll it back before "
            "investigating further.",
            "If the payment provider is down, turn on the queue-orders flag. Orders are then "
            "stored and charged once the provider recovers.",
        ],
    ),
    (
        "Afterwards",
        [
            "Write a blameless review within three business days of every SEV1 and SEV2. Each "
            "review names at least one follow-up action with an owner and a due date.",
        ],
    ),
]


def _pdf_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def build_handbook() -> None:
    writer = PdfWriter()
    writer.add_metadata({"/Title": "Fernhill Outfitters Employee Handbook"})
    fonts = DictionaryObject()
    for name, base in (("/F1", "/Helvetica"), ("/F2", "/Helvetica-Bold")):
        fonts[NameObject(name)] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(base),
            }
        )
    for number, (heading, *paragraphs) in enumerate(HANDBOOK, 1):
        page = writer.add_blank_page(612, 792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        lines = [f"BT /F2 22 Tf 72 700 Td ({_pdf_text(heading)}) Tj ET"]
        y = 660
        for paragraph in paragraphs:
            for line in textwrap.wrap(paragraph, 78):
                lines.append(f"BT /F1 12 Tf 72 {y} Td ({_pdf_text(line)}) Tj ET")
                y -= 17
            y -= 11
        lines.append(f"BT /F1 10 Tf 72 48 Td (Page {number} of {len(HANDBOOK)}) Tj ET")
        content = DecodedStreamObject()
        content.set_data("\n".join(lines).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(FILES / "Employee Handbook.pdf")


def build_runbook() -> None:
    document = docx.Document()
    for level, (heading, paragraphs) in enumerate(RUNBOOK):
        document.add_heading(heading, level=min(level, 1))
        for paragraph in paragraphs:
            document.add_paragraph(paragraph)
    document.save(FILES / "Incident Response Runbook.docx")


if __name__ == "__main__":
    build_handbook()
    build_runbook()
