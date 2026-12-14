import os
import tempfile
import threading
import time
from types import SimpleNamespace as NS

_tmp = tempfile.mkdtemp()
os.environ["ASSISTANT_HOME"] = _tmp
os.environ.pop("ANTHROPIC_API_KEY", None)

import pytest  # noqa: E402

from assistant import config, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.tasks import ReminderScheduler, TaskManager  # noqa: E402

notes_sent = []


@pytest.fixture(autouse=True)
def services():
    notes_sent.clear()
    ap = Approvals(lambda t, m: notes_sent.append((t, m)))
    ap.interactive_confirm = lambda d: True
    tools.SERVICES.approvals = ap
    yield ap


class FakeClient:
    """Scripted model: returns a queue of responses."""
    def __init__(self, responses):
        self.responses = list(responses)
        self.messages = NS(create=self._create)
        self.calls = 0

    def _create(self, **kw):
        self.calls += 1
        return self.responses.pop(0)


def text(t):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)])


def use(name, args, id="t1"):
    return NS(stop_reason="tool_use", content=[NS(type="tool_use", id=id, name=name, input=args)])


def test_agent_tool_loop_and_todo():
    c = FakeClient([use("add_todo", {"title": "call mom", "due": "2030-01-01T09:00"}), text("Added your reminder.")])
    out = Agent(c).run("remind me to call mom")
    assert out == "Added your reminder."
    assert "call mom" in tools.list_todos()
    assert "2030-01-01T09:00" in tools.list_todos()


def test_unknown_tool_and_errors_are_returned_not_raised():
    assert tools.execute_tool("nope", {}).startswith("ERROR")
    assert tools.execute_tool("add_todo", {"title": "x", "due": "garbage"}).startswith("ERROR")


def test_organize_plan_apply_undo(tmp_path):
    for n in ["a.pdf", "b.jpg", "c.zip", "d.unknownext", "e.crdownload"]:
        (tmp_path / n).write_text("x")
    (tmp_path / "folder").mkdir()
    plan = tools.execute_tool("organize_plan", {"folder": str(tmp_path)})
    assert "4 files" in plan and (tmp_path / "a.pdf").exists()  # nothing moved yet
    pid = plan.split("plan_id=")[1].split(":")[0]
    assert "Moved 4" in tools.execute_tool("organize_apply", {"plan_id": pid})
    assert (tmp_path / "Documents" / "a.pdf").exists() and (tmp_path / "Other" / "d.unknownext").exists()
    assert (tmp_path / "e.crdownload").exists()  # partial download untouched
    assert "Restored 4" in tools.execute_tool("organize_undo", {})
    assert (tmp_path / "a.pdf").exists()


def test_risky_action_denied_does_nothing(tmp_path, services):
    services.interactive_confirm = lambda d: False
    (tmp_path / "a.pdf").write_text("x")
    plan = tools.execute_tool("organize_plan", {"folder": str(tmp_path)})
    pid = plan.split("plan_id=")[1].split(":")[0]
    out = tools.execute_tool("organize_apply", {"plan_id": pid})
    assert "did not approve" in out and (tmp_path / "a.pdf").exists()


def test_run_code_needs_approval_and_runs(services):
    assert "hello" in tools.execute_tool("run_code", {"language": "python", "code": "print('hello')"})
    services.interactive_confirm = lambda d: False
    assert "did not approve" in tools.execute_tool("run_code", {"language": "python", "code": "print('no')"})


def test_risky_actions_are_logged_with_request_and_result(services, caplog):
    """Every risky action must leave a record of what was asked, whether it was approved, and what
    happened - not just exist silently unless something goes wrong."""
    import logging
    with caplog.at_level(logging.INFO, logger="safety"):
        tools.execute_tool("run_code", {"language": "python", "code": "print('logged')"})
    approval_logs = [r.message for r in caplog.records if r.name == "safety"]
    assert any("approved (foreground)" in m and "run_code" in m for m in approval_logs)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="tools"):
        tools.execute_tool("run_code", {"language": "python", "code": "print('logged')"})
    tool_logs = [r.message for r in caplog.records if r.name == "tools"]
    assert any("risky action done" in m and "run_code" in m and "logged" in m for m in tool_logs)

    caplog.clear()
    services.interactive_confirm = lambda d: False
    with caplog.at_level(logging.INFO, logger="safety"):
        tools.execute_tool("run_code", {"language": "python", "code": "print('denied')"})
    denial_logs = [r.message for r in caplog.records if r.name == "safety"]
    assert any("denied (foreground)" in m for m in denial_logs)


def test_blocked_and_workspace_paths():
    assert tools.execute_tool("read_file", {"path": "~/.ssh/id_rsa"}).startswith("ERROR")
    assert tools.execute_tool("write_file", {"path": "../escape.txt", "content": "x"}).startswith("ERROR")
    assert "Wrote" in tools.execute_tool("write_file", {"path": "ok/a.txt", "content": "hi"})


def test_notes_roundtrip():
    out = tools.execute_tool("save_note", {"title": "Test Note", "content": "body"})
    name = out.split("/")[-1]
    assert "body" in tools.execute_tool("read_note", {"name": name})


def test_background_task_runs_and_notifies():
    c = FakeClient([text("All done, summary here.")])
    tm = TaskManager(lambda tid, cancel: Agent(c, tid, cancel), lambda t, m: notes_sent.append((t, m)))
    tid = tm.start("do a thing")
    for _ in range(50):
        if store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"] == "done":
            break
        time.sleep(0.1)
    row = store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]
    assert row["status"] == "done" and "summary" in row["result"]
    assert any("finished" in t for t, _ in notes_sent)


def test_background_risky_action_waits_for_approval(services):
    c = FakeClient([use("run_code", {"language": "python", "code": "print('bg ok')"}), text("Ran it.")])
    tm = TaskManager(lambda tid, cancel: Agent(c, tid, cancel), lambda t, m: notes_sent.append((t, m)))
    tid = tm.start("run something")
    for _ in range(50):
        if services.list_pending():
            break
        time.sleep(0.1)
    pending = services.list_pending()
    assert len(pending) == 1 and pending[0]["task_id"] == tid
    assert services.resolve(pending[0]["id"], True)
    for _ in range(80):
        if store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"] == "done":
            break
        time.sleep(0.1)
    assert store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"] == "done"


def test_background_agents_cannot_spawn_tasks():
    names = {s["name"] for s in tools.schemas(background=True)}
    assert "start_background_task" not in names and "resolve_approval" not in names
    assert "start_background_task" in {s["name"] for s in tools.schemas()}


def test_model_can_never_self_approve(services):
    """There is no "resolve_approval" tool at all: approving/denying a pending action is only
    reachable through the QUICK_APPROVAL regex fast-path in main.handle(), matched against the
    user's own raw input before the model runs - never through a tool call the model (possibly
    steered by untrusted content it read) could make on its own."""
    assert "resolve_approval" not in {s["name"] for s in tools.schemas()}
    assert "resolve_approval" not in {s["name"] for s in tools.schemas(background=True)}
    assert tools.execute_tool("resolve_approval", {"approval_id": 1, "approve": True}) == "ERROR: unknown tool resolve_approval"


def test_reminder_fires_once():
    tools.execute_tool("add_todo", {"title": "stand up", "due": "2000-01-01T00:00"})
    s = ReminderScheduler(lambda t, m: notes_sent.append((t, m)))
    s.check_once()
    s.check_once()
    assert [m for t, m in notes_sent if t == "Reminder"].count("stand up") == 1


def test_history_trim_keeps_valid_pairs():
    a = Agent(None)
    for i in range(30):
        a.messages += [{"role": "user", "content": f"q{i}"},
                       {"role": "assistant", "content": [NS(type="tool_use", id=str(i), name="x", input={})]},
                       {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(i), "content": "r"}]},
                       {"role": "assistant", "content": [NS(type="text", text="ok")]}]
    a._trim(a.messages)
    assert len(a.messages) <= 40 and a.messages[0]["role"] == "user" and isinstance(a.messages[0]["content"], str)


def test_cancel_stops_agent():
    ev = threading.Event()
    ev.set()
    assert Agent(FakeClient([]), 1, ev).run("x") == "Cancelled."


# ------------------------------------------------------------ retry/backoff on external HTTP calls
class _FakeResp:
    def __init__(self, status_code, text="", json_body=None):
        self.status_code, self.text = status_code, text
        self._json = json_body if json_body is not None else {}
        self.request = NS()

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError(str(self.status_code), request=self.request, response=self)


def test_retry_succeeds_after_a_transient_server_error(monkeypatch):
    import httpx
    calls = []

    def fake_get(url, **kw):
        calls.append(time.time())
        return _FakeResp(503) if len(calls) < 3 else _FakeResp(200, json_body={"ok": True})
    monkeypatch.setattr(httpx, "get", fake_get)
    r = tools.http_get_with_retry("http://example.com", base_delay=0.01)
    assert r.json() == {"ok": True} and len(calls) == 3


def test_retry_gives_up_and_raises_the_last_error(monkeypatch):
    import httpx

    def fake_get(url, **kw):
        return _FakeResp(503)
    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(httpx.HTTPStatusError):
        tools.http_get_with_retry("http://example.com", attempts=3, base_delay=0.01)


def test_non_transient_error_is_not_retried(monkeypatch):
    import httpx
    calls = []

    def fake_get(url, **kw):
        calls.append(1)
        return _FakeResp(404)
    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(httpx.HTTPStatusError):
        tools.http_get_with_retry("http://example.com", attempts=3, base_delay=0.01)
    assert len(calls) == 1   # a 404 means "wrong URL", not "try again" - retrying would waste time for the same answer


def test_connection_errors_are_retried_then_raised(monkeypatch):
    import httpx
    calls = []

    def fake_get(url, **kw):
        calls.append(1)
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(httpx.ConnectError):
        tools.http_get_with_retry("http://example.com", attempts=3, base_delay=0.01)
    assert len(calls) == 3
