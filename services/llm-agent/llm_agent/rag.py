"""Lightweight hybrid retrieval over local Markdown, text, and PDF files."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pypdf import PdfReader

from llm_agent.contracts import RetrievedChunk

logger = logging.getLogger("llm_agent.rag")
logging.getLogger("pypdf").setLevel(logging.ERROR)

_TEXT_SUFFIXES = {".md", ".txt", ".pdf"}
_HEADING = re.compile(r"^#{1,6}\s+\S")
_TOKEN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_BM25_K1 = 1.5
_BM25_B = 0.75
_VEC_WEIGHT = 0.7
_BM25_WEIGHT = 0.3
_CACHE_VERSION = 1


@dataclass(frozen=True)
class _Chunk:
    chunk_id: str
    source: str
    content: str
    tokens: tuple[str, ...]
    vector: tuple[float, ...] | None


@dataclass(frozen=True)
class _Corpus:
    chunks: tuple[_Chunk, ...]
    df: dict[str, int]
    avgdl: float
    n_docs: int
    vectors_ready: bool


@dataclass(frozen=True)
class _LoadedFile:
    source: str
    rel: str
    digest: str
    chunks: tuple[str, ...]


def _empty_corpus() -> _Corpus:
    return _Corpus((), {}, 0.0, 0, False)


def tokenize(text: str) -> list[str]:
    """Chinese unigrams plus bigrams, and lowercased English/number words."""
    tokens: list[str] = []
    for match in _TOKEN.finditer(text.lower()):
        piece = match.group(0)
        if piece[0].isascii():
            tokens.append(piece)
            continue
        tokens.extend(piece)
        tokens.extend(piece[index : index + 2] for index in range(len(piece) - 1))
    return tokens


def chunk_text(text: str, chunk_size: int = 400, overlap: int = 60) -> list[str]:
    """Split on Markdown headings and blank lines, then window oversized blocks."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    return _chunk_sections(normalized, chunk_size, overlap)


def _chunk_sections(text: str, chunk_size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    for section in re.split(r"\n(?=#{1,6}\s+\S)", text):
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", section) if part.strip()]
        for block in _attach_headings(paragraphs):
            chunks.extend(_slide(block, chunk_size, overlap))
    return chunks


def _attach_headings(paragraphs: list[str]) -> list[str]:
    merged: list[str] = []
    index = 0
    while index < len(paragraphs):
        paragraph = paragraphs[index]
        lines = paragraph.split("\n")
        if len(lines) == 1 and _HEADING.match(lines[0]) and index + 1 < len(paragraphs):
            merged.append(f"{lines[0]}\n\n{paragraphs[index + 1]}")
            index += 2
            continue
        merged.append(paragraph)
        index += 1
    return merged


def _slide(text: str, chunk_size: int, overlap: int) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    step = max(1, chunk_size - max(overlap, 0))
    chunks: list[str] = []
    start = 0
    while start < len(text):
        piece = text[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        if start + chunk_size >= len(text):
            break
        start += step
    return chunks


def _idf(df: int, n_docs: int) -> float:
    if df <= 0:
        return math.log(1.0 + (n_docs + 0.5) / 0.5)
    return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))


def _bm25_term(tf: int, dl: int, avgdl: float, idf: float) -> float:
    if tf <= 0 or idf <= 0:
        return 0.0
    normalizer = 1.0 - _BM25_B + _BM25_B * (dl / avgdl)
    return idf * (tf * (_BM25_K1 + 1.0)) / (tf + _BM25_K1 * normalizer)


def normalized_bm25(
    query_tokens: list[str] | tuple[str, ...],
    doc_tokens: tuple[str, ...] | list[str],
    df: dict[str, int],
    n_docs: int,
    avgdl: float,
) -> float:
    """BM25 divided by the query's ideal score, so tiny corpora stay on [0, 1]."""
    if not query_tokens or n_docs <= 0:
        return 0.0
    frequencies = Counter(doc_tokens)
    doc_len = len(doc_tokens) or 1
    query_len = len(query_tokens) or 1
    average = avgdl if avgdl > 0 else 1.0
    raw = 0.0
    ideal = 0.0
    for term in set(query_tokens):
        seen = df.get(term, 0)
        weight = _idf(seen, n_docs)
        if seen > 0:
            raw += _bm25_term(frequencies.get(term, 0), doc_len, average, weight)
        ideal += _bm25_term(1, query_len, average, weight)
    if ideal <= 0:
        return 0.0
    return min(1.0, max(0.0, raw / ideal))


def _cosine(left: tuple[float, ...] | list[float], right: tuple[float, ...] | list[float]) -> float:
    if len(left) != len(right) or not left:
        raise ValueError("embedding dimensions do not match")
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for x_value, y_value in zip(left, right):
        dot += x_value * y_value
        left_norm += x_value * x_value
        right_norm += y_value * y_value
    if left_norm <= 0.0 or right_norm <= 0.0:
        return 0.0
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


def _embeddings_url(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/embeddings"):
        return url
    return f"{url}/embeddings"


def _read_document(path: Path, data: bytes) -> str:
    if path.suffix.lower() != ".pdf":
        return data.decode("utf-8-sig", errors="replace")
    reader = PdfReader(io.BytesIO(data))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return "\n\n".join(pages)


def _load_cache(path: Path | None) -> dict[str, Any]:
    empty: dict[str, Any] = {"version": _CACHE_VERSION, "files": {}}
    if path is None or not path.is_file():
        return empty
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("failed to read embedding cache %s: %s", path, exc)
        return empty
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), dict):
        return empty
    return payload


def _cached_vectors(cache: dict[str, Any], digest: str, model: str, count: int) -> list[list[float]] | None:
    entry = cache.get("files", {}).get(digest)
    if not isinstance(entry, dict) or entry.get("model") != model:
        return None
    raw_vectors = entry.get("vectors")
    if not isinstance(raw_vectors, list) or len(raw_vectors) != count:
        return None
    vectors: list[list[float]] = []
    for raw in raw_vectors:
        if not isinstance(raw, list) or not raw:
            return None
        try:
            vectors.append([float(value) for value in raw])
        except (TypeError, ValueError):
            return None
    return vectors


class HybridRetriever:
    """BM25 retriever with an optional OpenAI-compatible embedding reranker.

    Lexical search always works offline. Embeddings are fused in only when a
    model, API key, and base URL are all configured and the request succeeds.
    """

    def __init__(
        self,
        knowledge_dir: str | Path,
        *,
        cache_file: str | Path | None = None,
        chunk_size: int = 400,
        overlap: int = 60,
        min_score: float = 0.15,
        embedding_model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        embed_timeout_s: float = 8.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size 必须大于 0")
        if overlap < 0:
            raise ValueError("overlap 不能小于 0")
        self._knowledge_dir = Path(knowledge_dir)
        self._cache_file = None if cache_file is None else Path(cache_file)
        self._chunk_size = chunk_size
        self._overlap = overlap
        self._min_score = min_score
        self._embedding_model = (embedding_model or "").strip() or None
        self._api_key = (api_key or "").strip() or None
        self._base_url = (base_url or "").strip() or None
        self._embed_timeout_s = embed_timeout_s
        self._client = client
        self._corpus = _empty_corpus()
        self._lock = asyncio.Lock()

    async def reload(self) -> int:
        async with self._lock:
            if not self._knowledge_dir.is_dir():
                logger.warning("knowledge directory does not exist: %s", self._knowledge_dir)
                self._corpus = _empty_corpus()
                return 0
            loaded, errors = await asyncio.to_thread(self._scan)
            for rel, exc in errors:
                logger.warning("failed to read knowledge file %s: %s", rel, exc)
            chunks = await self._index_files(loaded)
            self._corpus = _build_corpus(chunks)
            return len(chunks)

    async def search(
        self,
        query: str,
        *,
        top_k: int = 3,
        timeout_s: float = 0.35,
    ) -> list[RetrievedChunk]:
        try:
            return await asyncio.wait_for(
                self._search(query, top_k=top_k, timeout_s=timeout_s),
                timeout=timeout_s,
            )
        except TimeoutError:
            logger.warning("knowledge search timed out after %.3fs", timeout_s)
            return []

    async def _search(self, query: str, *, top_k: int, timeout_s: float) -> list[RetrievedChunk]:
        corpus = self._corpus
        if top_k <= 0 or not corpus.chunks or not query.strip():
            return []
        query_vector: list[float] | None = None
        if corpus.vectors_ready:
            budget = min(self._embed_timeout_s, max(0.01, timeout_s * 0.6))
            try:
                vectors = await self._embed_inputs([query], budget)
                query_vector = vectors[0]
                sample = next(chunk.vector for chunk in corpus.chunks if chunk.vector is not None)
                if len(query_vector) != len(sample):
                    raise ValueError("query embedding dimension mismatch")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("query embedding failed, using BM25 only: %s", exc)
                query_vector = None
        return _rank(corpus, query, top_k, self._min_score, query_vector)

    def _embedding_enabled(self) -> bool:
        return bool(self._embedding_model and self._api_key and self._base_url)

    def _scan(self) -> tuple[list[_LoadedFile], list[tuple[str, Exception]]]:
        root = self._knowledge_dir
        loaded: list[_LoadedFile] = []
        errors: list[tuple[str, Exception]] = []
        files = [
            path
            for path in root.rglob("*")
            if path.is_file()
            and path.suffix.lower() in _TEXT_SUFFIXES
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
        ]
        files.sort(key=lambda path: path.relative_to(root).as_posix())
        for path in files:
            rel = path.relative_to(root).as_posix()
            try:
                data = path.read_bytes()
                text = _read_document(path, data)
            except Exception as exc:
                errors.append((rel, exc))
                continue
            pieces = tuple(chunk_text(text, self._chunk_size, self._overlap))
            loaded.append(
                _LoadedFile(
                    source=path.name,
                    rel=rel,
                    digest=hashlib.sha256(data).hexdigest(),
                    chunks=pieces,
                )
            )
        return loaded, errors

    async def _index_files(self, loaded: list[_LoadedFile]) -> list[_Chunk]:
        cache: dict[str, Any] | None = None
        dirty = False
        if self._embedding_enabled():
            cache = await asyncio.to_thread(_load_cache, self._cache_file)
        chunks: list[_Chunk] = []
        for item in loaded:
            vectors: list[list[float]] | None = None
            if cache is not None and item.chunks:
                assert self._embedding_model is not None
                vectors = _cached_vectors(cache, item.digest, self._embedding_model, len(item.chunks))
                if vectors is None:
                    try:
                        vectors = await self._embed_inputs(list(item.chunks), self._embed_timeout_s)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("embedding failed for %s, using BM25 only: %s", item.source, exc)
                        vectors = None
                    else:
                        cache.setdefault("files", {})[item.digest] = {
                            "model": self._embedding_model,
                            "vectors": vectors,
                        }
                        dirty = True
            for index, content in enumerate(item.chunks):
                vector = tuple(vectors[index]) if vectors is not None else None
                chunks.append(
                    _Chunk(
                        chunk_id=f"{item.rel}#{index}",
                        source=item.source,
                        content=content,
                        tokens=tuple(tokenize(content)),
                        vector=vector,
                    )
                )
        if dirty and cache is not None and self._cache_file is not None:
            try:
                await asyncio.to_thread(_write_cache, self._cache_file, cache)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("failed to write embedding cache %s: %s", self._cache_file, exc)
        return chunks

    async def _embed_inputs(self, inputs: list[str], timeout: float) -> list[list[float]]:
        if not inputs:
            return []
        if not self._embedding_enabled():
            raise RuntimeError("embedding is not configured")
        assert self._embedding_model is not None
        assert self._api_key is not None
        assert self._base_url is not None
        response = await self._post_embeddings(
            {
                "model": self._embedding_model,
                "input": inputs,
            },
            timeout,
        )
        response.raise_for_status()
        return _parse_embeddings(response.json(), len(inputs))

    async def _post_embeddings(self, payload: dict[str, Any], timeout: float) -> httpx.Response:
        assert self._api_key is not None
        assert self._base_url is not None
        headers = {"Authorization": f"Bearer {self._api_key}"}
        url = _embeddings_url(self._base_url)
        if self._client is not None:
            return await self._client.post(url, json=payload, headers=headers, timeout=timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, json=payload, headers=headers)


def _parse_embeddings(payload: Any, expected: int) -> list[list[float]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("embeddings response has no data")
    rows = [row for row in payload["data"] if isinstance(row, dict)]
    if any("index" in row for row in rows):
        rows.sort(key=lambda row: int(row.get("index", 0)))
    if len(rows) != expected:
        raise ValueError("embedding count does not match inputs")
    vectors: list[list[float]] = []
    for row in rows:
        embedding = row.get("embedding")
        if not isinstance(embedding, list) or not embedding:
            raise ValueError("embedding vector is empty")
        vectors.append([float(value) for value in embedding])
    return vectors


def _write_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _build_corpus(chunks: list[_Chunk]) -> _Corpus:
    df: dict[str, int] = {}
    for chunk in chunks:
        for term in set(chunk.tokens):
            df[term] = df.get(term, 0) + 1
    total_tokens = sum(len(chunk.tokens) for chunk in chunks)
    avgdl = total_tokens / len(chunks) if chunks else 0.0
    ready = bool(chunks) and all(chunk.vector is not None for chunk in chunks)
    return _Corpus(tuple(chunks), df, avgdl, len(chunks), ready)


def _rank(
    corpus: _Corpus,
    query: str,
    top_k: int,
    min_score: float,
    query_vector: list[float] | None,
) -> list[RetrievedChunk]:
    query_tokens = tokenize(query)
    if not query_tokens and query_vector is None:
        return []
    hits: list[RetrievedChunk] = []
    for chunk in corpus.chunks:
        lexical = normalized_bm25(query_tokens, chunk.tokens, corpus.df, corpus.n_docs, corpus.avgdl)
        if query_vector is not None and chunk.vector is not None:
            semantic = max(0.0, _cosine(query_vector, chunk.vector))
            score = _VEC_WEIGHT * semantic + _BM25_WEIGHT * lexical
        else:
            score = lexical
        if score > 0.0 and score >= min_score:
            hits.append(RetrievedChunk(chunk.chunk_id, chunk.source, chunk.content, score))
    hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    return hits[:top_k]
