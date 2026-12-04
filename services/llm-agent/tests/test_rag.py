"""临时目录下的混合检索：切块召回、低分过滤、硬超时与热更新。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import time
from pathlib import Path

import httpx

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from llm_agent.contracts import RetrievedChunk  # noqa: E402
from llm_agent.rag import HybridRetriever  # noqa: E402

# 足够被 400/60 滑窗切成多块，且首尾标记不会落在同一块里。
_LONG_TEXT = "起点蓝鲸标记" + ("填" * 1000) + "终点赤狐标记"

_PDF_PINE = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj
4 0 obj<</Length 73>>stream
BT /F1 24 Tf 72 720 Td (pine-pdf-token) Tj ET
endstream
endobj
5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
trailer<</Size 6/Root 1 0 R>>
startxref
0
%%EOF
"""


def test_markdown_chunks_and_precise_recall(tmp_path: Path) -> None:
    faq = tmp_path / "company_faq.md"
    faq.write_text(
        "# 开放时间\n\n"
        "音频助手的唯一排班口令是青柠时刻表，工作日每天 9:00 至 18:00 开放。\n\n"
        "# 退换货\n\n"
        "未激活硬件的唯一退换口令是琥珀退换码，签收后 7 天内可退。\n",
        encoding="utf-8",
    )
    (tmp_path / "long.md").write_text(_LONG_TEXT, encoding="utf-8")
    (tmp_path / "note.txt").write_text(
        "Ask for the BlueHarbor code at the desk.\n",
        encoding="utf-8",
    )
    retriever = HybridRetriever(tmp_path, min_score=0.15)

    async def scenario() -> None:
        total = await retriever.reload()
        # 两个短章节 + 长文至少三块滑窗 + 一条英文笔记。
        assert total >= 5

        hits = await retriever.search("青柠时刻表")
        assert hits
        assert hits[0].source == "company_faq.md"
        assert "company_faq.md" in hits[0].chunk_id
        assert "青柠时刻表" in hits[0].content
        assert "琥珀退换码" not in hits[0].content
        assert hits[0].score >= 0.15
        assert all(isinstance(hit, RetrievedChunk) for hit in hits)

        started = time.perf_counter()
        again = await retriever.search("青柠时刻表", top_k=3)
        elapsed = time.perf_counter() - started
        assert again and again[0].chunk_id == hits[0].chunk_id
        assert elapsed < 0.02, f"search took {elapsed:.4f}s"

        start_hits = await retriever.search("起点蓝鲸标记")
        end_hits = await retriever.search("终点赤狐标记")
        assert start_hits and start_hits[0].source == "long.md"
        assert end_hits and end_hits[0].source == "long.md"
        assert "起点蓝鲸标记" in start_hits[0].content
        assert "终点赤狐标记" in end_hits[0].content
        assert len(start_hits[0].content) <= 400
        assert len(end_hits[0].content) <= 400
        assert "终点赤狐标记" not in start_hits[0].content
        assert "起点蓝鲸标记" not in end_hits[0].content
        assert start_hits[0].chunk_id != end_hits[0].chunk_id

        english = await retriever.search("blueharbor")
        assert english and english[0].source == "note.txt"
        assert "BlueHarbor" in english[0].content

    asyncio.run(scenario())


def test_unrelated_and_low_score_return_empty(tmp_path: Path) -> None:
    (tmp_path / "faq.md").write_text(
        "音频助手的唯一排班口令是青柠时刻表，工作日开放。\n",
        encoding="utf-8",
    )

    async def scenario() -> None:
        normal = HybridRetriever(tmp_path, min_score=0.15)
        await normal.reload()
        assert await normal.search("量子纠缠黑洞奇点") == []
        assert await normal.search("青柠时刻表")

        strict = HybridRetriever(tmp_path, min_score=1e9)
        await strict.reload()
        assert await strict.search("青柠时刻表") == []

    asyncio.run(scenario())


def test_search_hard_timeout_returns_empty(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "faq.md").write_text("青柠时刻表在工作日开放。\n", encoding="utf-8")
    retriever = HybridRetriever(tmp_path)
    state = {"started": False, "finished": False}

    async def slow_search(query: str, **kwargs):
        state["started"] = True
        await asyncio.sleep(0.3)
        state["finished"] = True
        return [RetrievedChunk("faq.md#0", "faq.md", "青柠时刻表在工作日开放。", 0.9)]

    async def scenario() -> None:
        assert await retriever.reload() >= 1
        monkeypatch.setattr(retriever, "_search", slow_search)
        started = time.perf_counter()
        hits = await retriever.search("青柠时刻表", timeout_s=0.05)
        elapsed = time.perf_counter() - started
        assert hits == []
        assert state["started"] is True
        assert state["finished"] is False
        assert elapsed < 0.2

    asyncio.run(scenario())


def test_reload_hot_update(tmp_path: Path) -> None:
    live = tmp_path / "live.md"
    live.write_text("旧知识口令是松果电台。\n", encoding="utf-8")
    retriever = HybridRetriever(tmp_path)

    async def scenario() -> None:
        assert await retriever.reload() >= 1
        original = await retriever.search("松果电台")
        assert original and original[0].source == "live.md"
        assert "松果电台" in original[0].content

        live.write_text("新知识口令是桂花糕点。\n", encoding="utf-8")
        (tmp_path / "extra.txt").write_text("补充口令是核桃酥糖。\n", encoding="utf-8")
        assert await retriever.reload() >= 2

        assert await retriever.search("松果电台") == []
        fresh = await retriever.search("桂花糕点")
        assert fresh and fresh[0].source == "live.md"
        assert "桂花糕点" in fresh[0].content
        added = await retriever.search("核桃酥糖")
        assert added and added[0].source == "extra.txt"
        assert "核桃酥糖" in added[0].content

    asyncio.run(scenario())


def test_broken_pdf_warns_and_valid_pdf_still_searchable(tmp_path: Path, caplog) -> None:
    (tmp_path / "manual.pdf").write_bytes(_PDF_PINE)
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4\nnot-really")
    (tmp_path / "ok.md").write_text("旁路口令是松果电台。\n", encoding="utf-8")
    retriever = HybridRetriever(tmp_path)
    caplog.set_level(logging.WARNING, logger="llm_agent.rag")

    async def scenario() -> None:
        total = await retriever.reload()
        assert total >= 2
        pdf_hits = await retriever.search("pine-pdf-token")
        assert pdf_hits and pdf_hits[0].source == "manual.pdf"
        assert "pine-pdf-token" in pdf_hits[0].content
        md_hits = await retriever.search("松果电台")
        assert md_hits and md_hits[0].source == "ok.md"

    asyncio.run(scenario())
    assert any("broken.pdf" in record.message for record in caplog.records)


def test_embedding_cache_and_query_failure_falls_back(tmp_path: Path) -> None:
    doc = tmp_path / "faq.md"
    doc.write_text("旧知识口令是青柠时刻表。\n", encoding="utf-8")
    cache = tmp_path / "cache" / "rag_cache.json"
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        assert str(request.url).rstrip("/").endswith("/embeddings")
        assert body["model"] == "text-embedding-v3"
        assert request.headers["authorization"] == "Bearer test-key"
        inputs = body["input"]
        assert isinstance(inputs, list) and inputs
        if inputs == ["琥珀退换码"]:
            return httpx.Response(503, json={"error": "down"})
        data = [{"index": i, "embedding": [1.0, 0.0]} for i, _text in enumerate(inputs)]
        return httpx.Response(200, json={"data": data})

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            retriever = HybridRetriever(
                tmp_path,
                cache_file=cache,
                embedding_model="text-embedding-v3",
                api_key="test-key",
                base_url="http://embed.local/v1",
                client=client,
            )
            first = await retriever.reload()
            assert first >= 1
            assert calls["n"] == 1
            assert await retriever.reload() == first
            assert calls["n"] == 1
            cached = json.loads(cache.read_text(encoding="utf-8"))
            digest = hashlib.sha256(doc.read_bytes()).hexdigest()
            assert digest in json.dumps(cached)

            doc.write_text("新知识口令是琥珀退换码。\n", encoding="utf-8")
            assert await retriever.reload() >= 1
            assert calls["n"] == 2
            new_digest = hashlib.sha256(doc.read_bytes()).hexdigest()
            assert new_digest in json.dumps(json.loads(cache.read_text(encoding="utf-8")))

            hits = await retriever.search("琥珀退换码")
            assert calls["n"] == 3
            assert hits and hits[0].source == "faq.md"
            assert "琥珀退换码" in hits[0].content

    asyncio.run(scenario())


def test_embedding_fusion_prefers_vector_neighbor(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("共享口令是青柠时刻表。文档甲。\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("共享口令是青柠时刻表。文档乙。\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = []
        for index, text in enumerate(body["input"]):
            if "文档乙" in text or text == "青柠时刻表":
                vector = [1.0, 0.0]
            else:
                vector = [0.0, 1.0]
            data.append({"index": index, "embedding": vector})
        return httpx.Response(200, json={"data": data})

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            retriever = HybridRetriever(
                tmp_path,
                cache_file=tmp_path / "rag_cache.json",
                embedding_model="text-embedding-v3",
                api_key="test-key",
                base_url="http://embed.local/v1/",
                client=client,
            )
            assert await retriever.reload() == 2
            hits = await retriever.search("青柠时刻表", top_k=2)
            assert len(hits) == 2
            assert hits[0].source == "b.md"
            assert hits[0].score >= hits[1].score
            assert "文档乙" in hits[0].content

    asyncio.run(scenario())
