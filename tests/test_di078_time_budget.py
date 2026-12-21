"""DI-078: a story task gets a longer limit, and its agent is told what the limit is."""
from __future__ import annotations

import asyncio

import pytest

import agents.runner as runner
import shared.scrum_flow as sf
from shared.models import Task, TaskType
from worker.handlers import agent_run


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("STORY_TIMEOUT_SECS", raising=False)


def test_story_timeout_default_project_and_environment(monkeypatch):
    assert sf.story_timeout(None) == 3600
    assert sf.story_timeout({"task_timeout": 5400}) == 5400
    monkeypatch.setenv("STORY_TIMEOUT_SECS", "900")
    assert sf.story_timeout({"task_timeout": 5400}) == 900


@pytest.mark.parametrize("bad", ["", "soon", "0", "-5", None])
def test_story_timeout_ignores_a_value_that_is_not_a_positive_number(monkeypatch, bad):
    if bad is not None:
        monkeypatch.setenv("STORY_TIMEOUT_SECS", bad)
    assert sf.story_timeout({"task_timeout": bad}) == 3600


@pytest.mark.parametrize("role", agent_run.TIMED_ROLES)
def test_time_budget_names_the_limit_for_every_timed_role(role):
    assert "killed after 90 minutes" in agent_run.time_budget(role, 5400)


def test_time_budget_is_empty_for_other_tasks_and_falls_back_to_the_agent_default():
    assert agent_run.time_budget(None, 3600) == ""
    assert agent_run.time_budget("scrum_master", 900) == ""
    assert agent_run.time_budget("tester", 30) == ""
    assert "killed after 30 minutes" in agent_run.time_budget("tester", None)
    assert "killed after 30 minutes" in agent_run.time_budget("tester", "x")


def _sent_prompt(monkeypatch, payload: dict) -> str:
    seen = {}

    async def fake(**kw):
        seen.update(kw)
        return {"ok": True, "agent": "claude", "response": "done", "failover": [], "requested": "claude"}

    monkeypatch.setattr(runner, "run_agent", fake)
    monkeypatch.setattr(runner, "finish_result", lambda *a, **k: None)
    asyncio.run(agent_run.handle_agent_run(Task(type=TaskType.agent_run, payload=payload, created_by="test")))
    return seen["prompt"]


def test_the_handler_puts_the_limit_before_the_task_prompt(monkeypatch):
    sent = _sent_prompt(monkeypatch, {"agent": "claude", "role": "tester", "timeout": 3600, "prompt": "Test story S-1."})
    assert sent.startswith("TIME LIMIT: this run is killed after 60 minutes")
    assert sent.endswith("\n\nTest story S-1.")


def test_the_handler_leaves_a_plain_question_untouched(monkeypatch):
    assert _sent_prompt(monkeypatch, {"agent": "claude", "prompt": "What is up?"}) == "What is up?"


def test_dispatched_story_tasks_carry_the_project_limit(monkeypatch):
    from tests.test_scrum_flow import Queue, _run, _t
    q = Queue()
    _run(q, [_t("t1", "dev_frontend")])
    story = [p for p in q.payloads() if p["role"] in ("dev_frontend", "tester", "reviewer")]
    assert len(story) >= 3 and all(p["timeout"] == sf.STORY_TIMEOUT_SECS for p in story)
