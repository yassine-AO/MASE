"""Bounded multipart parsing and private PDF storage."""

import logging
import ntpath
import re
from collections.abc import AsyncIterator
from os import SEEK_END
from pathlib import Path, PureWindowsPath
from shutil import copyfileobj
from typing import BinaryIO
from unicodedata import category
from uuid import uuid4

from fastapi import HTTPException, Request
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from python_multipart.exceptions import FormParserError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from backend.adapters.pdf import MAX_PAGES
from backend.api.settings import Settings
from backend.database.models import UploadRow
from backend.database.repository import TraceRepository
from backend.schemas.enums import utc_now

logger = logging.getLogger(__name__)
_CHUNK_SIZE = 64 * 1024
_MULTIPART_ALLOWANCE = 64 * 1024
_PDF_HEADER = re.compile(rb"%PDF-(1\.[0-7]|2\.0)(\r|\n)")


class MultipartTooLarge(MultiPartException):
    pass


async def receive_pdf_form(request: Request, max_bytes: int) -> FormData:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "multipart/form-data":
        raise HTTPException(415, "Expected multipart/form-data.")

    async def limited_stream() -> AsyncIterator[bytes]:
        received = 0
        try:
            async for chunk in request.stream():
                received += len(chunk)
                if received > max_bytes + _MULTIPART_ALLOWANCE:
                    raise MultipartTooLarge("Upload exceeds the size limit.")
                yield chunk
        except ClientDisconnect:
            raise MultiPartException("Upload disconnected.") from None

    parser = MultiPartParser(request.headers, limited_stream(), max_files=1, max_fields=0)
    try:
        return await parser.parse()
    except MultipartTooLarge:
        raise HTTPException(413, "Upload exceeds the size limit.") from None
    except (MultiPartException, FormParserError):
        raise HTTPException(400, "Invalid multipart upload.") from None


async def store_pdf(
    file: UploadFile, settings: Settings, repository: TraceRepository,
) -> UploadRow:
    name = file.filename or ""
    if (
        not name or len(name) > 255 or name.rstrip(". ") != name
        or _windows_reserved(name)
        or any(char in '<>:"/\\|?*' or category(char).startswith("C") for char in name)
    ):
        raise HTTPException(422, "Invalid filename.")
    if Path(name).suffix.lower() != ".pdf" or file.content_type != "application/pdf":
        raise HTTPException(415, "Expected a PDF filename and application/pdf content type.")
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(413, "Upload exceeds the size limit.")

    upload_id = uuid4()
    storage_key = f"{upload_id}.pdf"
    destination = settings.upload_dir.resolve() / storage_key
    try:
        size = await run_in_threadpool(_write_pdf, file.file, destination, settings.max_upload_bytes)
    except OSError:
        raise HTTPException(503, "Upload storage unavailable.") from None

    row = UploadRow(
        upload_id=upload_id, original_name=name, storage_key=storage_key,
        mime_type="application/pdf", size_bytes=size, uploaded_at=utc_now(),
    )
    try:
        await repository.store_upload(row)
    except BaseException:
        try:
            await run_in_threadpool(destination.unlink, missing_ok=True)
        except OSError:
            logger.error("Could not clean up upload %s", upload_id)
        raise
    return row


def _windows_reserved(name: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def _write_pdf(source: BinaryIO, destination: Path, max_bytes: int) -> int:
    size = source.seek(0, SEEK_END)
    if size > max_bytes:
        raise HTTPException(413, "Upload exceeds the size limit.")
    source.seek(0)
    head = source.read(9)
    if not head:
        raise HTTPException(422, "Empty PDF.")
    if not _PDF_HEADER.fullmatch(head):
        raise HTTPException(422, "Invalid PDF signature.")
    source.seek(max(0, size - _CHUNK_SIZE))
    # PdfReader may tolerate a partial EOF marker even in strict mode.
    if not source.read(_CHUNK_SIZE).rstrip(b"\x00\t\n\f\r ").endswith(b"%%EOF"):
        raise HTTPException(422, "Invalid PDF end marker.")
    source.seek(0)
    try:
        with PdfReader(source, strict=True) as reader:
            if reader.is_encrypted:
                raise HTTPException(422, "Encrypted PDFs are not supported.")
            if len(reader.pages) > MAX_PAGES:
                raise HTTPException(422, f"PDF exceeds {MAX_PAGES} pages.")
            if reader.root_object.get("/Type") != "/Catalog" or len(reader.pages) == 0:
                raise HTTPException(422, "Invalid PDF structure.")
    except (PyPdfError, LookupError, RecursionError, TypeError, ValueError):
        raise HTTPException(422, "Invalid PDF structure.") from None
    source.seek(0)

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = destination.open("xb")
    try:
        with output:
            copyfileobj(source, output, length=_CHUNK_SIZE)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return size
