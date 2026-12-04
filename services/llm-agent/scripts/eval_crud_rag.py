"""从 CRUD-RAG 抽样，评测 HybridRetriever，以及语音模式端到端 SSE。"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llm_agent.rag import HybridRetriever  # noqa: E402

_THINK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CHAR = re.compile(r"[^\w]+", re.UNICODE)


def char_f1(prediction: str, gold: str) -> float:
    """字符级 F1。去掉空白和标点，思考标签不计入答案。"""
    predicted = _normalize(prediction)
    expected = _normalize(gold)
    if not predicted and not expected:
        return 1.0
    if not predicted or not expected:
        return 0.0
    overlap = sum((Counter(predicted) & Counter(expected)).values())
    precision = overlap / len(predicted)
    recall = overlap / len(expected)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def prepare(
    crud_root: Path,
    eval_dir: Path,
    *,
    num_qa: int,
    num_distractors: int,
    seed: int,
) -> dict[str, Any]:
    """抽出若干道单文档题和干扰新闻，写成 data/crud_eval/docs/*.md。"""
    if num_qa < 1:
        raise SystemExit("num-qa 必须大于 0")
    if num_distractors < 0:
        raise SystemExit("num-distractors 不能小于 0")
    items = _load_qa(crud_root)
    if len(items) < num_qa:
        raise SystemExit(f"questanswer_1doc 只有 {len(items)} 条，不够抽取 {num_qa} 条")
    rng = random.Random(seed)
    chosen = rng.sample(items, num_qa)
    gold_text = {item["news"].strip() for item in chosen}
    pool = _distractor_pool(crud_root, gold_text)
    if len(pool) < num_distractors:
        raise SystemExit(f"干扰新闻只有 {len(pool)} 篇，不够抽取 {num_distractors} 篇")
    distractors = rng.sample(pool, num_distractors) if num_distractors else []

    docs = eval_dir / "docs"
    if docs.exists():
        shutil.rmtree(docs)
    docs.mkdir(parents=True)
    questions: list[dict[str, str]] = []
    used_names: set[str] = set()
    for item in chosen:
        source = _unique_name(f"qa_{_safe(item['id'])}.md", used_names)
        (docs / source).write_text(f"# {item['id']}\n\n{item['news']}\n", encoding="utf-8")
        questions.append(
            {
                "id": item["id"],
                "question": item["question"],
                "answer": item["answer"],
                "news": item["news"],
                "source": source,
            }
        )
    for index, text in enumerate(distractors, start=1):
        (docs / f"dist_{index:04d}.md").write_text(text + "\n", encoding="utf-8")
    payload = {
        "seed": seed,
        "num_qa": num_qa,
        "num_distractors": num_distractors,
        "questions": questions,
    }
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "questions.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "num_qa": num_qa,
        "num_distractors": num_distractors,
        "question_ids": [item["id"] for item in questions],
        "docs": len(questions) + len(distractors),
    }


def retrieval(eval_dir: Path, *, top_k: int, timeout_ms: int) -> dict[str, Any]:
    """用本地 HybridRetriever 计算 Hit@1、Hit@3、MRR@3 和检索耗时。"""
    if top_k < 1:
        raise SystemExit("top-k 必须大于 0")
    if timeout_ms < 0:
        raise SystemExit("timeout-ms 不能小于 0")
    questions = _read_questions(eval_dir)
    docs = eval_dir / "docs"
    if not docs.is_dir():
        raise SystemExit(f"找不到文档目录 {docs}")
    return asyncio.run(_retrieval(docs, questions, top_k=top_k, timeout_ms=timeout_ms))


def e2e(eval_dir: Path, *, base_url: str, limit: int) -> dict[str, Any]:
    """对语音模式 SSE 计算 TTFT、总耗时、Char-F1 和思考标签泄漏。"""
    if limit < 1:
        raise SystemExit("limit 必须大于 0")
    questions = _read_questions(eval_dir)[:limit]
    items: list[dict[str, Any]] = []
    url = base_url.rstrip("/") + "/v1/chat/completions"
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=5.0)) as client:
        for item in questions:
            items.append(_ask(client, url, item))
    f1_values = [float(item["char_f1"]) for item in items]
    ttft_values = [float(item["ttft_ms"]) for item in items]
    total_values = [float(item["total_ms"]) for item in items]
    return {
        "n": len(items),
        "think_leaks": sum(1 for item in items if item["think_leak"]),
        "mean_char_f1": sum(f1_values) / len(f1_values) if f1_values else 0.0,
        "mean_ttft_ms": sum(ttft_values) / len(ttft_values) if ttft_values else 0.0,
        "mean_total_ms": sum(total_values) / len(total_values) if total_values else 0.0,
        "p50_ttft_ms": _percentile(ttft_values, 0.50),
        "p95_ttft_ms": _percentile(ttft_values, 0.95),
        "p50_total_ms": _percentile(total_values, 0.50),
        "p95_total_ms": _percentile(total_values, 0.95),
        "items": items,
    }


def format_retrieval(report: dict[str, Any]) -> str:
    lines = [
        f"题数 {report['n']}",
        f"Hit@1 {report['hit_at_1']:.3f} ({report['hit_at_1_count']}/{report['n']})",
        f"Hit@3 {report['hit_at_3']:.3f} ({report['hit_at_3_count']}/{report['n']})",
        f"MRR@3 {report['mrr_at_3']:.3f}",
        f"检索耗时 P50 {_ms(report['p50_ms'])} ms    P95 {_ms(report['p95_ms'])} ms",
        f"未命中 {len(report['misses'])}",
    ]
    for miss in report["misses"]:
        if miss["top"]:
            top = ", ".join(f"{hit['source']}({hit['score']:.3f})" for hit in miss["top"])
        else:
            top = "(无)"
        lines.append(f"- {miss['id']} {miss['question'][:80]}")
        lines.append(f"  top: {top}")
    return "\n".join(lines)


def format_prepare(report: dict[str, Any], eval_dir: Path) -> str:
    return (
        f"已写入 {eval_dir / 'docs'}："
        f"{report['num_qa']} 道题 + {report['num_distractors']} 篇干扰，共 {report['docs']} 篇 .md"
    )


def format_e2e(report: dict[str, Any]) -> str:
    lines = [
        f"题数 {report['n']}",
        f"Char-F1 {_ms(report['mean_char_f1'])}",
        f"TTFT P50 {_ms(report['p50_ttft_ms'])} ms    P95 {_ms(report['p95_ttft_ms'])} ms",
        f"总耗时 P50 {_ms(report['p50_total_ms'])} ms    P95 {_ms(report['p95_total_ms'])} ms",
        f"<think> 泄漏 {report['think_leaks']}/{report['n']}",
    ]
    for item in report["items"]:
        flag = "泄漏" if item["think_leak"] else "干净"
        preview = str(item.get("answer") or item.get("error") or "").replace("\n", " ")[:40]
        lines.append(
            f"- {item['id']} ttft {_ms(item['ttft_ms'])} ms  "
            f"total {_ms(item['total_ms'])} ms  "
            f"f1 {_ms(item['char_f1'])}  {flag}  {preview}"
        )
    return "\n".join(lines)


def _normalize(text: str) -> str:
    visible = _THINK.sub("", text)
    visible = re.sub(r"</?think>", "", visible, flags=re.IGNORECASE)
    return _CHAR.sub("", visible)


def _load_qa(crud_root: Path) -> list[dict[str, str]]:
    path = crud_root / "data" / "crud_split" / "split_merged.json"
    if not path.is_file():
        raise SystemExit(f"找不到 {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_items = payload.get("questanswer_1doc") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        raise SystemExit("split_merged.json 里没有 questanswer_1doc")
    items: list[dict[str, str]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        news = _text(raw.get("news1"))
        question = _text(raw.get("questions"))
        answer = _text(raw.get("answers"))
        if not news or not question or not answer:
            continue
        items.append(
            {
                "id": _text(raw.get("ID")) or f"item-{len(items) + 1}",
                "news": news,
                "question": question,
                "answer": answer,
            }
        )
    return items


def _distractor_pool(crud_root: Path, gold_text: set[str]) -> list[str]:
    docs = crud_root / "data" / "80000_docs"
    if not docs.is_dir():
        raise SystemExit(f"找不到 {docs}")
    seen: set[str] = set()
    pool: list[str] = []
    for path in sorted(docs.glob("documents_dup_part_*")):
        if not path.is_file():
            continue
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                text = line.strip()
                if not text or text in gold_text or text in seen:
                    continue
                seen.add(text)
                pool.append(text)
    return pool


def _read_questions(eval_dir: Path) -> list[dict[str, Any]]:
    path = eval_dir / "questions.json"
    if not path.is_file():
        raise SystemExit(f"找不到 {path}，先跑 prepare")
    payload = json.loads(path.read_text(encoding="utf-8"))
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(questions, list) or not questions:
        raise SystemExit(f"{path} 里没有题目")
    return [item for item in questions if isinstance(item, dict)]


async def _retrieval(
    docs: Path,
    questions: list[dict[str, Any]],
    *,
    top_k: int,
    timeout_ms: int,
) -> dict[str, Any]:
    retriever = HybridRetriever(docs, min_score=0.15)
    await retriever.reload()
    timeout_s = timeout_ms / 1000
    latencies: list[float] = []
    hit1 = 0
    hit3 = 0
    reciprocal = 0.0
    misses: list[dict[str, Any]] = []
    for item in questions:
        started = time.perf_counter()
        hits = await retriever.search(
            str(item.get("question") or ""),
            top_k=top_k,
            timeout_s=timeout_s,
        )
        latencies.append((time.perf_counter() - started) * 1000)
        rank = _gold_rank(hits, str(item.get("source") or ""))
        if rank == 1:
            hit1 += 1
        if rank is not None and rank <= 3:
            hit3 += 1
            reciprocal += 1.0 / rank
        else:
            misses.append(
                {
                    "id": item.get("id"),
                    "question": str(item.get("question") or ""),
                    "source": item.get("source"),
                    "top": [
                        {"source": hit.source, "score": hit.score}
                        for hit in hits[:3]
                    ],
                }
            )
    total = len(questions)
    return {
        "n": total,
        "hit_at_1": hit1 / total if total else 0.0,
        "hit_at_3": hit3 / total if total else 0.0,
        "mrr_at_3": reciprocal / total if total else 0.0,
        "hit_at_1_count": hit1,
        "hit_at_3_count": hit3,
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
        "misses": misses,
    }


def _gold_rank(hits: list[Any], source: str) -> int | None:
    for index, hit in enumerate(hits, start=1):
        if hit.source == source and index <= 3:
            return index
    return None


def _ask(client: httpx.Client, url: str, item: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "messages": [{"role": "user", "content": str(item.get("question") or "")}],
        "stream": True,
        "output_mode": "voice",
    }
    started = time.perf_counter()
    ttft_ms: float | None = None
    parts: list[str] = []
    raw: list[str] = []
    error = ""
    try:
        with client.stream("POST", url, json=payload) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                raw.append(line)
                content = _delta_content(line)
                if content and ttft_ms is None:
                    ttft_ms = (time.perf_counter() - started) * 1000
                if content:
                    parts.append(content)
    except httpx.HTTPError as exc:
        error = str(exc)
    total_ms = (time.perf_counter() - started) * 1000
    answer = "".join(parts)
    leaked = any("<think>" in line.lower() or "</think>" in line.lower() for line in raw)
    if not leaked and ("<think>" in answer.lower() or "</think>" in answer.lower()):
        leaked = True
    return {
        "id": item.get("id"),
        "ttft_ms": total_ms if ttft_ms is None else ttft_ms,
        "total_ms": total_ms,
        "char_f1": 0.0 if error else char_f1(answer, str(item.get("answer") or "")),
        "think_leak": leaked,
        "answer": _normalize(answer) and _visible_preview(answer),
        "error": error,
    }


def _visible_preview(answer: str) -> str:
    visible = _THINK.sub("", answer)
    visible = re.sub(r"</?think>", "", visible, flags=re.IGNORECASE)
    return visible.strip()


def _delta_content(line: str) -> str:
    if not line.startswith("data:"):
        return ""
    data = line[5:].strip()
    if not data or data == "[DONE]":
        return ""
    try:
        event = json.loads(data)
    except json.JSONDecodeError:
        return ""
    choices = event.get("choices") if isinstance(event, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    delta = choices[0].get("delta")
    if not isinstance(delta, dict):
        return ""
    content = delta.get("content")
    return content if isinstance(content, str) else ""


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * fraction
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(piece for item in value if (piece := _text(item)))
    if value is None:
        return ""
    return str(value).strip()


def _safe(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return cleaned or "item"


def _unique_name(name: str, used: set[str]) -> str:
    if name not in used:
        used.add(name)
        return name
    stem = name[:-3] if name.endswith(".md") else name
    index = 2
    while True:
        candidate = f"{stem}_{index}.md"
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def _ms(value: float) -> str:
    return f"{value:.3f}"


def _write_report(eval_dir: Path, name: str, report: dict[str, Any]) -> None:
    (eval_dir / name).write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="CRUD-RAG 迷你评测")
    sub = parser.add_subparsers(dest="command", required=True)

    prepare_parser = sub.add_parser("prepare", help="抽样题目和干扰文档")
    prepare_parser.add_argument("--crud-root", required=True)
    prepare_parser.add_argument("--num-qa", type=int, default=50)
    prepare_parser.add_argument("--num-distractors", type=int, default=150)
    prepare_parser.add_argument("--seed", type=int, default=42)
    prepare_parser.add_argument("--eval-dir", default="data/crud_eval")

    retrieval_parser = sub.add_parser("retrieval", help="纯检索基线")
    retrieval_parser.add_argument("--eval-dir", default="data/crud_eval")
    retrieval_parser.add_argument("--top-k", type=int, default=3)
    retrieval_parser.add_argument("--timeout-ms", type=int, default=350)

    e2e_parser = sub.add_parser("e2e", help="语音模式端到端 SSE")
    e2e_parser.add_argument("--eval-dir", default="data/crud_eval")
    e2e_parser.add_argument("--base-url", default="http://127.0.0.1:8103")
    e2e_parser.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    if args.command == "prepare":
        eval_dir = Path(args.eval_dir)
        report = prepare(
            Path(args.crud_root),
            eval_dir,
            num_qa=args.num_qa,
            num_distractors=args.num_distractors,
            seed=args.seed,
        )
        print(format_prepare(report, eval_dir))
        return
    if args.command == "retrieval":
        eval_dir = Path(args.eval_dir)
        report = retrieval(eval_dir, top_k=args.top_k, timeout_ms=args.timeout_ms)
        _write_report(eval_dir, "retrieval_report.json", report)
        print(format_retrieval(report))
        return
    eval_dir = Path(args.eval_dir)
    report = e2e(eval_dir, base_url=args.base_url, limit=args.limit)
    _write_report(eval_dir, "e2e_report.json", report)
    print(format_e2e(report))


if __name__ == "__main__":
    main()
