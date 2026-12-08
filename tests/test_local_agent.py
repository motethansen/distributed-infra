"""The local model (Ollama on pop-os): what is routed to it, and what happens when it cannot do the job."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from agents import failover as fo
from agents import local_agent, router, runner


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(fo, "COOLDOWN_FILE", tmp_path / "cooldowns.json")
    monkeypatch.delenv("OLLAMA_URL", raising=False)


def _agents(monkeypatch, local_ok=True):
    ran = []

    def make(name):
        async def run(**kwargs):
            ran.append((name, kwargs.get("model", "")))
            if name == "local" and not local_ok:
                return {"ok": False, "agent": "local", "error": "unreachable", "failure_kind": "unavailable"}
            return {"ok": True, "agent": name, "response": "done"}
        return run

    monkeypatch.setattr(runner, "_load_agents", lambda: None)
    monkeypatch.setattr(runner, "AGENTS", {n: make(n) for n in ("claude", "codex", "agy", "deepseek", "local")})
    return ran


def _server(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.parametrize("kind", ["classify", "extract", "reformat", "summarize", "email", "finance"])
def test_mechanical_summary_and_private_kinds_go_local_first(kind):
    agent, model = router.route_chain(task_kind=kind)[0]
    assert agent == "local" and model


@pytest.mark.parametrize("kind", ["code", "review", "plan", "verify", "research", "draft"])
def test_other_work_stays_where_it_was(kind):
    assert router.route_chain(task_kind=kind)[0][0] != "local"


def test_private_work_never_reaches_a_non_private_provider():
    chain = [a for a, _ in router.route_chain(task_kind="summarize", sensitivity="private")]
    assert chain[:2] == ["local", "claude"] and "deepseek" not in chain


def test_naming_local_means_no_cloud_fallback(monkeypatch):
    ran = _agents(monkeypatch, local_ok=False)
    r = asyncio.run(runner.run_agent(agent="local", prompt="x", task_kind="summarize"))
    assert not r["ok"] and [a for a, _ in ran] == ["local"]


def test_routed_task_falls_back_to_cloud_when_local_is_down(monkeypatch):
    ran = _agents(monkeypatch, local_ok=False)
    r = asyncio.run(runner.run_agent(prompt="x", sensitivity="private"))
    assert r["ok"] and r["answered_by"] == "claude" and [a for a, _ in ran] == ["local", "claude"]


def test_routed_task_with_a_working_directory_skips_the_text_only_model(monkeypatch):
    ran = _agents(monkeypatch)
    asyncio.run(runner.run_agent(prompt="x", task_kind="classify", cwd="/tmp"))
    assert ran[0][0] == "claude"


def test_a_prompt_that_would_be_cut_off_is_refused(monkeypatch):
    _server(monkeypatch, lambda req: pytest.fail("must not call the server"))
    r = asyncio.run(local_agent.run("x" * 60_000))
    assert not r["ok"] and r["failure_kind"] == "too_long" and fo.classify(r["error"], "local", r["failure_kind"])


@pytest.mark.parametrize("message,done,kind", [("", "stop", "empty"), ("half an ans", "length", "truncated")])
def test_unusable_answers_are_failures(monkeypatch, message, done, kind):
    _server(monkeypatch, lambda req: httpx.Response(200, json={"message": {"content": message}, "done_reason": done}))
    r = asyncio.run(local_agent.run("hi"))
    assert not r["ok"] and r["failure_kind"] == kind


def test_answer_and_usage(monkeypatch):
    seen = {}

    def handler(req):
        import json
        seen.update(json.loads(req.content), url=str(req.url))
        return httpx.Response(200, json={"message": {"content": "billing"}, "done_reason": "stop",
                                         "prompt_eval_count": 12, "eval_count": 3})

    _server(monkeypatch, handler)
    monkeypatch.setattr(local_agent.socket, "gethostname", lambda: "mac-mini.local")
    model = router.local_model_for("classify")
    r = asyncio.run(local_agent.run("classify this", model=model))
    assert r["ok"] and r["response"] == "billing" and r["usage"] == {"tokens_in": 12, "tokens_out": 3, "cost_usd": 0.0}
    assert seen["url"] == "http://pop-os:11434/api/chat" and seen["model"] == model
    assert seen["options"]["num_ctx"] == local_agent.CONTEXT_TOKENS


def test_on_the_model_host_it_uses_loopback(monkeypatch):
    monkeypatch.setattr(local_agent.socket, "gethostname", lambda: "pop-os")
    assert local_agent._base_url() == "http://127.0.0.1:11434"
