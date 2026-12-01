"""Подготовка окружения для тестов.

1. До импорта приложения подменяем базу на временную SQLite (боевая taxi.db не трогается).
2. Даём фикстуру client — обычный fastapi.testclient.TestClient с запущенным приложением.
"""
import os
import tempfile
from pathlib import Path

import pytest

# --- Подмена БД (обязательно до `from app...`): app.config читает DB_URL при импорте.
TEST_DB_PATH = Path(tempfile.gettempdir()) / "taxi_test.db"
os.environ["DB_URL"] = f"sqlite:///{TEST_DB_PATH.as_posix()}"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-only-32-bytes-min"
# SSE присылает ": ping" раз в секунду, чтобы тест не ждал 15 секунд.
os.environ["SSE_HEARTBEAT_SECONDS"] = "1"

from fastapi.testclient import TestClient  # noqa: E402  # импорт после настройки окружения

from app.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Offer, Order, User  # noqa: E402


@pytest.fixture(scope="session")
def client():
    """Один TestClient на все тесты: SSE-шина приложения живёт в одном event loop."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean_db(client):
    """Перед каждым тестом чистим таблицы — тесты не зависят друг от друга."""
    # Порядок важен из-за внешних ключей: отклики -> заказы -> пользователи.
    with engine.begin() as connection:
        for model in (Offer, Order, User):
            connection.execute(model.__table__.delete())
