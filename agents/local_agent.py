#!/usr/bin/env python3
"""
Local agent — the models served by Ollama on pop-os, reached over the tailnet.

Nothing leaves the home network, so it may take private work. It is text only: no shell and no file
access, so a task that names a working directory is not routed to it (agents/runner.py).

Every failure here is free of side effects (nothing ran), so the failover layer may always hand the
task to the next agent: pop-os off or waiting for its disk password, a prompt too long for the context
window, an empty or cut-off answer.

Settings (environment): OLLAMA_URL, LOCAL_AGENT_CONTEXT, LOCAL_AGENT_TIMEOUT_SECS.
Model strengths and defaults: `local` section of config/routing.yaml.

CLI usage:
  python agents/local_agent.py "summarise: ..."
  python agents/local_agent.py --model gemma4:26b "review this paragraph: ..."
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agents.deepseek_agent import _is_text_only_failure  # noqa: E402
from agents.router import local_settings  # noqa: E402

# The server runs with this window (OLLAMA_CONTEXT_LENGTH). Ollama silently drops the start of a longer
# prompt, so a prompt that would not fit is refused here instead.
CONTEXT_TOKENS = int(os.environ.get("LOCAL_AGENT_CONTEXT", "16384"))
REPLY_TOKENS = 4096                  # room kept for the answer
CHARS_PER_TOKEN = 3.5                # cautious estimate for English and code
DEFAULT_TIMEOUT_SECS = int(os.environ.get("LOCAL_AGENT_TIMEOUT_SECS", "900"))
CONNECT_TIMEOUT_SECS = 5             # pop-os off: move on quickly

SYSTEM_PROMPT = (
    "You are a text-only assistant. You have no shell, no file access and no tools. Never write tool calls "
    "or command invocations as markup. Work only from the text you are given; if it is not enough, say so."
)


def _base_url() -> str:
    """OLLAMA_URL if set. On the model host itself use loopback: Ollama only listens there, and the
    host's own name resolves to 127.0.1.1. Everywhere else use the tailnet name."""
    if os.environ.get("OLLAMA_URL"):
        return os.environ["OLLAMA_URL"].rstrip("/")
    s = local_settings()
    if socket.gethostname().split(".")[0].lower() == str(s.get("host", "")).lower():
        return "http://127.0.0.1:11434"
    return str(s.get("url") or "http://127.0.0.1:11434").rstrip("/")


def _failure(error: str, model: str, kind: str = "unavailable") -> dict:
    return {"ok": False, "agent": "local", "model": model, "error": error, "failure_kind": kind}


async def run(prompt: str, model: str = "", cwd: str | None = None, timeout: int | None = None) -> dict:
    s = local_settings()
    effective_model = model or str(s.get("default_model") or "gpt-oss:20b")
    estimate = int(len(prompt) / CHARS_PER_TOKEN)
    if estimate > CONTEXT_TOKENS - REPLY_TOKENS:
        return _failure(f"prompt too long for the local model (about {estimate} tokens, room for "
                        f"{CONTEXT_TOKENS - REPLY_TOKENS})", effective_model, "too_long")
    try:
        import httpx
    except ImportError:
        return _failure("httpx not installed. Run: pip install httpx", effective_model)

    body = {
        "model": effective_model,
        "stream": False,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        "options": {"num_ctx": CONTEXT_TOKENS},
    }
    spec = (s.get("models") or {}).get(effective_model) or {}
    if "think" in spec:
        body["think"] = spec["think"]       # reasoning tokens are slow on this hardware

    limit = timeout if timeout is not None else DEFAULT_TIMEOUT_SECS
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(limit, connect=CONNECT_TIMEOUT_SECS)) as client:
            resp = await client.post(f"{_base_url()}/api/chat", json=body)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as e:
        return _failure(f"local model server error {e.response.status_code}: {e.response.text[:200]}", effective_model)
    except Exception as e:                  # connect error, timeout, bad JSON
        return _failure(f"local model server unreachable or too slow ({type(e).__name__})", effective_model)

    text = ((data.get("message") or {}).get("content") or "").strip()
    usage = {"tokens_in": data.get("prompt_eval_count"), "tokens_out": data.get("eval_count"), "cost_usd": 0.0}
    if not text:
        result = _failure("local model returned an empty answer", effective_model, "empty")
    elif data.get("done_reason") == "length":
        result = _failure("local model answer was cut off at the context limit", effective_model, "truncated")
    elif _is_text_only_failure(text):
        result = _failure("local model printed a tool call as text: it is text-only, so no work was done",
                          effective_model, "text_only")
    else:
        result = {"ok": True, "agent": "local", "model": effective_model, "response": text}
    result["usage"], result["llm"] = usage, True
    return result


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("prompt")
    parser.add_argument("--model", default="")
    args = parser.parse_args()
    result = asyncio.run(run(args.prompt, args.model))
    print(result.get("response") or result.get("error"))
    sys.exit(0 if result.get("ok") else 1)
