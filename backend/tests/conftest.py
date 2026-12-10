import os

import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["APP_ENV"] = "test"
os.environ["AI_PROVIDER"] = "gemini"
os.environ["AI_API_KEY"] = ""
os.environ["OCR_MODEL"] = "gemini-3.8-flash"
os.environ["VOICE_CORRECTION_MODEL"] = "gemini-3.8-flash"
os.environ["BOOTSTRAP_TOKEN"] = "test-bootstrap-token"
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough"

import app.models  # noqa: E402, F401
from app.core.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None

from app.db.base import Base  # noqa: E402
from app.db.session import get_engine  # noqa: E402
from app.main import app  # noqa: E402

get_settings.cache_clear()
get_engine.cache_clear()


@pytest.fixture(autouse=True)
def reset_database():
    engine = get_engine()
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
