import os
import tempfile

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
os.environ["GROQ_API_KEY"] = ""          # tests never reach a real service
os.environ["SPEAK"] = "0"

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """No pointer and no real Mac in tests, whatever the machine."""
    from assistant import config, macos, pointer
    monkeypatch.setattr(config, "SHOW_POINTER", False)
    monkeypatch.setattr(macos, "IS_MAC", False)
    pointer._state.update(proc=None, starting=False, failed="", at=None)
    yield
