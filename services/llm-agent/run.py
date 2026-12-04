"""Start the LangGraph agent on 127.0.0.1:8103."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv


def main() -> None:
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root))
    load_dotenv(root / ".env")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    for name in ("openai", "httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    from llm_agent.server import app

    (root / "llm-agent.pid").write_text(str(os.getpid()) + "\n")
    uvicorn.run(app, host="127.0.0.1", port=8103, log_level="info")


if __name__ == "__main__":
    main()
