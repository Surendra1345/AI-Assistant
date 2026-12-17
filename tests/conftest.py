import pytest


@pytest.fixture(autouse=True)
def _fresh_follow_on():
    """The router remembers what the last command opened ("open chrome" ... "search X"): start each test clean."""
    from assistant import router
    def clean():
        router._opened.update(app="", at=0.0)
        router._last_search.update(q="", site="google", browser=None, at=0.0)
        router._pending.update(q="", at=0.0)
    clean()
    yield
    clean()
