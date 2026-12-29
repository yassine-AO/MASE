"""Read text PDFs without ever joining two pages into a single citation."""
from pathlib import Path
from threading import Lock

import pymupdf

MAX_PAGES = 100
MAX_CHUNKS = 256
# MuPDF does not support concurrent calls in multiple threads.
_pdf_lock = Lock()


class DocumentError(Exception):
    """Safe message suitable for a run trace."""


def chunks(text: str):
    while text:
        if len(text) <= 450:
            yield text
            return
        end = text.rfind(" ", 300, 451)
        if end < 0:
            end = 450
        yield text[:end]
        start = text.find(" ", end - 55, end)
        text = text[start + 1 if start >= 0 else end:].lstrip()


def extract(path: Path) -> tuple[int, list[tuple[int, str]]]:
    passages = []
    with _pdf_lock, pymupdf.open(path) as doc:
        if not doc.is_pdf or doc.needs_pass or not 1 <= len(doc) <= MAX_PAGES:
            raise DocumentError(f"Expected a readable PDF of 1–{MAX_PAGES} pages.")
        for number in range(1, len(doc) + 1):
            try:
                raw = doc[number - 1].get_text("text", sort=True)
            except (RuntimeError, ValueError):
                continue
            text = " ".join(raw.replace("\x00", "").replace("\ufffd", "").split())
            if not any(c.isalnum() for c in text):
                continue
            for passage in chunks(text):
                passages.append((number, passage))
                if len(passages) > MAX_CHUNKS:
                    raise DocumentError("Too much text. Split the PDF into smaller files.")
        if not passages:
            raise DocumentError("No readable text. Run OCR on scanned pages first.")
        return len(doc), passages
