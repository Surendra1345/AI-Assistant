import pytest


@pytest.fixture(autouse=True)
def _fresh_follow_on():
    """The router remembers what the last command opened ("open chrome" ... "search X"): start each test clean."""
    from assistant import router
    router._opened.update(app="", at=0.0)
    yield
    router._opened.update(app="", at=0.0)
