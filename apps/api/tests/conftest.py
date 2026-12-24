import pytest

from app.coverage.feeds import FEEDS_ENV_VAR, clear_feed_cache


@pytest.fixture(autouse=True)
def news_feeds_off(monkeypatch):
    monkeypatch.setenv(FEEDS_ENV_VAR, "off")
    clear_feed_cache()
    yield
    clear_feed_cache()
