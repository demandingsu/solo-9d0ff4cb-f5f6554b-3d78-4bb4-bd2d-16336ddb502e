"""运行配置。数据库路径可用环境变量 ``DB_PATH`` 覆盖。

默认放在项目根目录的 ``data/guide.db``；Docker 中通过 compose 挂载到
``/data/guide.db`` 并由 ``DB_PATH`` 指向。
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def db_path() -> str:
    path = os.environ.get("DB_PATH", "").strip()
    if path:
        return path
    return str(PROJECT_ROOT / "data" / "guide.db")


def cors_origins() -> list[str]:
    raw = os.environ.get("CORS_ORIGINS", "*").strip()
    if raw == "*" or not raw:
        return ["*"]
    return [item.strip() for item in raw.split(",") if item.strip()]
