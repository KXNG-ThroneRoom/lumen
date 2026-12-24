import pytest

from app.background import BACKGROUND_ENV_VAR
from app.coverage.feeds import FEEDS_ENV_VAR, clear_feed_cache


@pytest.fixture(autouse=True)
def outside_sources_off(monkeypatch):
    monkeypatch.setenv(FEEDS_ENV_VAR, "off")
    monkeypatch.setenv(BACKGROUND_ENV_VAR, "off")
    clear_feed_cache()
    yield
    clear_feed_cache()
