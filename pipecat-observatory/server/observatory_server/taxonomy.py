"""读取帧分类与配色。配置目录里的 taxonomy.yaml 优先于包内默认文件。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PACKAGED_TAXONOMY = Path(__file__).resolve().parent / "defaults" / "taxonomy.yaml"


class Taxonomy:
    def __init__(self, config_dir: Path | None) -> None:
        self.config_dir = config_dir

    def path(self) -> Path:
        if self.config_dir is not None:
            candidate = self.config_dir / "taxonomy.yaml"
            if candidate.is_file():
                return candidate
        return PACKAGED_TAXONOMY

    def document(self) -> dict[str, Any]:
        data = yaml.safe_load(self.path().read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "categories" not in data or "rules" not in data:
            raise RuntimeError(f"invalid taxonomy file: {self.path()}")
        return data
