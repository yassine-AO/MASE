"""Build an immutable per-upload index once and search it with cosine distance."""
import asyncio
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from backend.adapters.embeddings import embed
from backend.adapters.pdf import DocumentError, extract
from backend.database.models import DocumentChunk, UploadRow


class DocumentIndex:
    def __init__(self, sessions, directory: Path):
        self.sessions = sessions
        self.directory = directory
        self._build = asyncio.Lock()

    async def ensure(self, upload_id: UUID) -> int:
        async with self._build:
            async with self.sessions() as db:
                upload = await db.get(UploadRow, upload_id)
                if upload is None:
                    raise DocumentError("Unknown PDF.")
                if upload.page_count:
                    return upload.page_count
                path = self.directory / upload.storage_key

            count, passages = await asyncio.to_thread(extract, path)
            vectors = await asyncio.to_thread(embed, [text for _, text in passages])
            async with self.sessions.begin() as db:
                upload = await db.get(UploadRow, upload_id, with_for_update=True)
                if not upload.page_count:
                    upload.page_count = count
                    for i, ((page, text), vector) in enumerate(zip(passages, vectors, strict=True)):
                        db.add(DocumentChunk(upload_id=upload_id, ordinal=i, page=page,
                                             passage=text, embedding=vector))
            return count

    async def retrieve(self, upload_id: UUID, question: str | None):
        c = DocumentChunk
        stmt = select(c.ordinal, c.page, c.passage).where(c.upload_id == upload_id)
        if question:
            vector, = await asyncio.to_thread(embed, [question], query=True)
            stmt = stmt.order_by(c.embedding.cosine_distance(vector)).limit(6)
        async with self.sessions() as db:
            rows = (await db.execute(stmt.order_by(c.ordinal))).all()
            pages = await db.scalars(select(c.page).where(c.upload_id == upload_id).distinct())
            return {i: (page, text) for i, page, text in rows}, set(pages)
