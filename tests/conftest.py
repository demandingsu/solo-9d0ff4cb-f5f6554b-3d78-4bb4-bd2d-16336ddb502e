"""pytest 公共夹具：在导入应用前把 SQLite 指向临时文件。"""

import os
import tempfile
from pathlib import Path

import pytest

_TMP_DIR = Path(tempfile.mkdtemp(prefix="guide-test-"))
os.environ["DB_PATH"] = str(_TMP_DIR / "test_guide.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c
