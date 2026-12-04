"""CRUD-RAG 迷你库抽样、检索基线指标，以及语音模式 SSE 打分。"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SERVICE_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import eval_crud_rag as crud  # noqa: E402


def _crud_root(root: Path) -> None:
    split = {
        "questanswer_1doc": [
            {
                "ID": "gold-a",
                "news1": "国家卫生健康委发布启明行动，防控儿童青少年近视。",
                "questions": "这项活动针对哪个群体？",
                "answers": "儿童青少年近视",
            },
            {
                "ID": "gold-b",
                "news1": "英特尔发布 XeSS 1.2.0，支持动态分辨率缩放。",
                "questions": "XeSS 新版本号是什么？",
                "answers": "1.2.0",
            },
            {
                "ID": "gold-c",
                "news1": "博物馆周二闭馆，其余时间 9 点开馆。",
                "questions": "博物馆哪天闭馆？",
                "answers": "周二",
            },
        ]
    }
    data = root / "data"
    (data / "crud_split").mkdir(parents=True)
    (data / "crud_split" / "split_merged.json").write_text(
        json.dumps(split, ensure_ascii=False),
        encoding="utf-8",
    )
    docs = data / "80000_docs"
    docs.mkdir()
    (docs / "documents_dup_part_1_part_1").write_text(
        "干扰甲：城南菜市场价格平稳。\n"
        "干扰乙：地铁二号线周末延长运营。\n"
        "国家卫生健康委发布启明行动，防控儿童青少年近视。\n",
        encoding="utf-8",
    )
    (docs / "documents_dup_part_2_part_1").write_text(
        "干扰丙：港口今日吞吐量为十二万吨。\n",
        encoding="utf-8",
    )
    (docs / "documents_hallu.txt_part_1").write_text(
        "幻觉专文：这段只能来自 hallu 文件。\n",
        encoding="utf-8",
    )


def test_prepare_writes_gold_docs_and_distractors_only(tmp_path: Path) -> None:
    root = tmp_path / "CRUD_RAG"
    _crud_root(root)
    out = tmp_path / "crud_eval"
    (out / "docs").mkdir(parents=True)
    (out / "docs" / "stale.md").write_text("旧文件不该留下", encoding="utf-8")

    report = crud.prepare(root, out, num_qa=2, num_distractors=3, seed=7)
    again = crud.prepare(root, out, num_qa=2, num_distractors=3, seed=7)

    docs = sorted(path.name for path in (out / "docs").glob("*.md"))
    assert report["num_qa"] == 2
    assert report["num_distractors"] == 3
    assert len(docs) == 5
    assert "stale.md" not in docs
    assert again["question_ids"] == report["question_ids"]

    payload = json.loads((out / "questions.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in payload["questions"]] == report["question_ids"]
    blob = "\n".join(path.read_text(encoding="utf-8") for path in (out / "docs").glob("*.md"))
    assert "幻觉专文" not in blob
    gold_news = set()
    for item in payload["questions"]:
        text = (out / "docs" / item["source"]).read_text(encoding="utf-8")
        assert item["news"] in text
        assert item["source"].startswith("qa_")
        assert item["source"].endswith(".md")
        gold_news.add(item["news"].strip())
    distractors = [name for name in docs if name.startswith("dist_")]
    assert len(distractors) == 3
    for name in distractors:
        assert (out / "docs" / name).read_text(encoding="utf-8").strip() not in gold_news


def test_prepare_rejects_short_pools(tmp_path: Path) -> None:
    root = tmp_path / "CRUD_RAG"
    _crud_root(root)
    try:
        crud.prepare(root, tmp_path / "out", num_qa=9, num_distractors=1, seed=1)
    except SystemExit as exc:
        assert "questanswer_1doc" in str(exc)
    else:
        raise AssertionError("expected SystemExit")


def test_retrieval_scores_hit_and_lists_misses(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "qa_gold.md").write_text(
        "音频助手的唯一排班口令是青柠时刻表，工作日开放。\n",
        encoding="utf-8",
    )
    (docs / "dist_0001.md").write_text("今天的菜谱是红烧狮子头。\n", encoding="utf-8")
    questions = {
        "questions": [
            {
                "id": "hit",
                "question": "青柠时刻表",
                "answer": "工作日开放",
                "source": "qa_gold.md",
            },
            {
                "id": "miss",
                "question": "量子纠缠黑洞奇点",
                "answer": "无",
                "source": "qa_gold.md",
            },
        ]
    }
    (tmp_path / "questions.json").write_text(json.dumps(questions, ensure_ascii=False), encoding="utf-8")

    report = crud.retrieval(tmp_path, top_k=3, timeout_ms=350)

    assert report["n"] == 2
    assert report["hit_at_1"] == 0.5
    assert report["hit_at_3"] == 0.5
    assert report["mrr_at_3"] == 0.5
    assert report["p50_ms"] >= 0
    assert report["p95_ms"] >= report["p50_ms"]
    assert [item["id"] for item in report["misses"]] == ["miss"]
    assert report["misses"][0]["top"] == []


def test_char_f1_ignores_whitespace_and_punctuation() -> None:
    assert crud.char_f1("儿童青少年近视", "儿童青少年近视") == 1.0
    assert crud.char_f1("儿童 青少年近视。", "儿童青少年近视") == 1.0
    assert crud.char_f1("港口吞吐", "儿童青少年近视") == 0.0
    assert crud.char_f1("", "儿童青少年近视") == 0.0
    assert abs(crud.char_f1("儿童青少年近视", "儿童青少年近视问题") - 0.875) < 1e-9


class _SseHandler(BaseHTTPRequestHandler):
    bodies: list[dict] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        payload = json.loads(raw.decode("utf-8"))
        _SseHandler.bodies.append(payload)
        question = payload["messages"][0]["content"]
        if "泄漏" in question:
            content = "<think>隐藏</think>周二闭馆"
        else:
            content = "儿童青少年近视"
        chunk = {
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}
            ]
        }
        body = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def test_e2e_scores_voice_sse(tmp_path: Path) -> None:
    questions = {
        "questions": [
            {
                "id": "q1",
                "question": "针对哪个群体？",
                "answer": "儿童青少年近视问题",
                "source": "qa_q1.md",
            },
            {
                "id": "q2",
                "question": "请回答并泄漏思考",
                "answer": "周二",
                "source": "qa_q2.md",
            },
            {
                "id": "q3",
                "question": "不该被跑到",
                "answer": "无",
                "source": "qa_q3.md",
            },
        ]
    }
    (tmp_path / "questions.json").write_text(json.dumps(questions, ensure_ascii=False), encoding="utf-8")
    _SseHandler.bodies = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        report = crud.e2e(tmp_path, base_url=f"http://127.0.0.1:{port}", limit=2)
    finally:
        server.shutdown()
        thread.join(timeout=2)

    assert len(_SseHandler.bodies) == 2
    assert all(body["stream"] is True for body in _SseHandler.bodies)
    assert all(body["output_mode"] == "voice" for body in _SseHandler.bodies)
    assert report["n"] == 2
    assert report["think_leaks"] == 1
    expected_f1 = (
        crud.char_f1("儿童青少年近视", "儿童青少年近视问题")
        + crud.char_f1("周二闭馆", "周二")
    ) / 2
    assert abs(report["mean_char_f1"] - expected_f1) < 1e-9
    assert report["items"][0]["think_leak"] is False
    assert report["items"][1]["think_leak"] is True
    assert report["items"][0]["ttft_ms"] >= 0
    assert report["items"][0]["total_ms"] >= report["items"][0]["ttft_ms"]
