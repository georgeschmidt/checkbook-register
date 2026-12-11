"""Every test runs against an empty, temporary data folder, never your own."""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="register-tests-"))
# Set before config is imported, so a developer's .env can't point us elsewhere.
os.environ["REGISTER_HOME"] = str(TMP)
os.environ["REGISTER_ADJUSTMENT_CATEGORY"] = "Misc"
os.environ["REGISTER_EMBEDDINGS"] = "0"
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import db  # noqa: E402
import register  # noqa: E402


@pytest.fixture
def home(monkeypatch):
    assert config.HOME == TMP.resolve()
    for p in TMP.iterdir():
        shutil.rmtree(p)
    monkeypatch.setattr(config, "find_claude", lambda: None)   # never call Claude
    register.main(["init"])
    return config.HOME


@pytest.fixture
def conn(home):
    c = db.connect()
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture
def samples(home):
    """The two made-up pages, loaded: five entries, one balance that is off."""
    for p in (ROOT / "samples").glob("*.json"):
        shutil.copy(p, config.INBOX_DIR)
    register.main(["ingest"])


@pytest.fixture
def client(samples):
    from fastapi.testclient import TestClient
    import dashboard
    with TestClient(dashboard.create_app()) as c:
        yield c
