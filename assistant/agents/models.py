"""A model per agent, set in .env, so an agent is tied to its job and not to a model.

    AGENT_<NAME>_MODEL=provider:model     e.g. groq:openai/gpt-oss-120b, groq:llama-3.1-8b-instant,
                                          ollama:llama3.2:3b, gemini:gemini-3.5-flash-lite
    (a bare model name is a Groq model; empty = the usual order, GROQ_MODEL then Ollama)

When the agent's own model can't answer (a limit, no network), the usual order is tried, so one provider's limit
stops one agent's first choice, not Jarvis.
"""
from __future__ import annotations

import os
from typing import Callable, Iterator

from .. import config

DEFAULTS = {
    "router": "groq:llama-3.1-8b-instant",     # a small fast model: it only picks an agent
    "main": "",
    "messenger": "",
    "writer": "",
    "coder": "",
    "analyst": "",
    "screen": "",
}


def spec(agent: str) -> str:
    return os.environ.get(f"AGENT_{agent.upper()}_MODEL", DEFAULTS.get(agent, "")).strip()


def _split(model_spec: str) -> tuple:
    head, sep, rest = model_spec.partition(":")
    if sep and head in ("groq", "ollama", "gemini"):
        return head, rest
    return "groq", model_spec


def _endpoint(provider: str, model: str):
    if provider == "groq" and config.GROQ_API_KEY:
        return ("groq", config.GROQ_URL, {"Authorization": f"Bearer {config.GROQ_API_KEY}"}, model)
    if provider == "ollama":
        return ("ollama", config.OLLAMA_URL.rstrip("/") + "/v1", {}, model)
    return None


def chat_for(agent: str) -> Callable[[list], Iterator[str]]:
    """A chat function (messages -> pieces of text) for this agent's model, falling back to the usual order."""
    from ..brain import Unavailable, stream_chat
    model_spec = spec(agent)
    if not model_spec:
        return stream_chat
    provider, model = _split(model_spec)

    def chat(messages: list) -> Iterator[str]:
        started = False
        try:
            if provider == "gemini":
                pieces = _gemini(messages, model)
            else:
                ep = _endpoint(provider, model)
                if ep is None:
                    raise Unavailable(f"{provider} isn't set up")
                pieces = stream_chat(messages, endpoints=[ep])
            for piece in pieces:
                started = True
                yield piece
        except Exception:
            if started:
                raise
            yield from stream_chat(messages)
    return chat


def _gemini(messages: list, model: str) -> Iterator[str]:
    from .. import gemini
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [{"role": "model" if m["role"] == "assistant" else "user", "text": m["content"]}
             for m in messages if m["role"] != "system"]
    yield from gemini.stream(system, turns, model=model, max_tokens=1500)


def complete(agent: str, system: str, user: str, chat: Callable = None) -> str:
    """The whole answer of this agent's model to one request."""
    chat = chat or chat_for(agent)
    return "".join(chat([{"role": "system", "content": system}, {"role": "user", "content": user}])).strip()
