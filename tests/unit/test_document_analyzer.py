import asyncio
import json

import pymupdf
import pytest

from backend.adapters.llm import BaseLLMAdapter, LLMResponse
from backend.adapters.pdf import DocumentError, extract
from backend.services.document_analyzer.analysis import Finding, analyze, verify


def test_pages_and_gaps(tmp_path):
    path = tmp_path / "demo.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), "Solar power")
        pdf.new_page()
        pdf.new_page().insert_text((50, 50), "Wind power")
        pdf.save(path)
    assert extract(path) == (3, [(1, "Solar power"), (3, "Wind power")])


def test_blank_and_over_limit(tmp_path):
    for n in (1, 101):
        with pymupdf.open() as pdf:
            for _ in range(n):
                pdf.new_page()
            path = tmp_path / f"{n}.pdf"
            pdf.save(path)
        with pytest.raises(DocumentError):
            extract(path)


@pytest.mark.parametrize("source,quote", [(1, "wind"), (0, "invented"), (0, " ")])
def test_fabricated_evidence(source, quote):
    with pytest.raises(DocumentError):
        verify([Finding(source=source, quote=quote, claim="test")], {0: (3, "wind")})


class SectionLLM(BaseLLMAdapter):
    async def generate(self, request):
        batch = json.loads(request.messages[1].content)["passages"]
        first = next(iter(batch))
        finding = {"source": int(first), "claim": "Energy", "quote": batch[first]}
        return LLMResponse(content=json.dumps({"findings": [finding]}), model="fixture", latency_ms=1)


def test_summary_includes_last_batch():
    passages = {i: (i+1, f"Energy {i}") for i in range(13)}
    result = asyncio.run(analyze(SectionLLM(), passages, "summary", "Summarize"))
    assert [item.page for item in verify(result, passages)] == [1, 13]
