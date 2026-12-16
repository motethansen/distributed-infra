"""The desktop pop-up for a task that needs the owner says what to do, not only what went wrong."""
import pytest
from fastapi.testclient import TestClient

from shared.models import Task


@pytest.fixture
def mod(tmp_path, monkeypatch):
    from tests.test_scrum_responses import _load
    return _load(tmp_path, monkeypatch)


def task(**kw):
    return Task(type="agent_run", created_by="test", assigned_to="thinkpad-x1", **kw)


@pytest.mark.parametrize("notes,expected", [
    ("claude CLI timed out after 1800s", "Ask the scrum desk for molbot to find what takes the time"),
    ("Not logged in. Please run /login", "Sign the claude CLI in again on thinkpad-x1"),
    ("usage limit reached", "The claude usage limit is reached"),
    ("stale: worker lost", "Check the worker on thinkpad-x1"),
    ("tests failed", "Ask the scrum desk for molbot to fix it"),
])
def test_the_instruction_follows_the_reason_and_comes_first(mod, notes, expected):
    message = mod._popup_message(task(project="molbot", agent="claude"), notes, "")
    assert message.startswith("Do this: " + expected) and message.endswith("Why: " + notes)


def test_the_workers_own_action_wins(mod):
    assert mod._popup_message(task(), "IMAP login failed", "Check the app password.").startswith(
        "Do this: Check the app password. Why: IMAP")


def test_a_task_with_no_project_points_at_da(mod):
    message = mod._popup_message(task(), "boom", "")
    assert "/da and type: failures" in message


def test_the_endpoint_raises_the_popup_with_the_instruction(mod, monkeypatch):
    shown = {}
    monkeypatch.setattr(mod, "_notify", lambda **kw: shown.update(kw))
    client = TestClient(mod.app)
    from tests.test_board_accept import KEY
    created = client.post("/tasks", json={"type": "agent_run", "payload": {"prompt": "x"}}, headers=KEY).json()
    r = client.post(f"/tasks/{created['id']}/needs-human", params={"notes": "boom"}, headers=KEY)
    assert r.status_code == 200
    assert shown["message"].startswith("Do this: ") and shown["subtitle"].endswith(created["id"][:8])
