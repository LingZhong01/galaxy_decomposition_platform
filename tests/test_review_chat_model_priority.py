import asyncio
from unittest.mock import AsyncMock

from app import chat_service


def test_claude_uses_personal_config_without_machine_user_settings(monkeypatch):
    class Process:
        returncode = 0

        async def communicate(self, input):
            return b'{"result":"OK"}', b""

    start = AsyncMock(return_value=Process())
    monkeypatch.setattr(chat_service.asyncio, "create_subprocess_exec", start)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://default.example")
    profile = {
        "base_url": "https://personal.example",
        "api_key": "fake-personal-key",
        "model_name": "personal-model",
    }

    assert asyncio.run(chat_service.run_claude("hello", model_config=profile)) == "OK"
    args, kwargs = start.call_args
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--model") + 1] == "personal-model"
    assert kwargs["env"]["ANTHROPIC_BASE_URL"] == profile["base_url"]
    assert kwargs["env"]["ANTHROPIC_AUTH_TOKEN"] == profile["api_key"]

    asyncio.run(chat_service.run_claude("hello"))
    args, kwargs = start.call_args
    assert args[args.index("--setting-sources") + 1] == "user"
    assert kwargs["env"]["ANTHROPIC_BASE_URL"] == "https://default.example"


def test_open_review_conversation_switches_to_latest_profile(monkeypatch):
    monkeypatch.setattr(chat_service, "PREPARED_CONVERSATIONS", {})
    monkeypatch.setattr(chat_service, "CONVERSATION_LOCKS", {})
    run_model = AsyncMock(return_value="OK")
    monkeypatch.setattr(chat_service, "run_configured_model", run_model)
    personal = {"model_name": "personal-model", "fingerprint": "personal"}

    async def exercise():
        await chat_service.prepare(chat_service.PrepareRequest(
            conversation_id="test", fit_task_id="task", context_digest="digest",
        ))
        default_session = run_model.call_args.kwargs["session_id"]
        history = [{"role": "assistant", "content": "previous reply"}]
        await chat_service.respond(chat_service.ChatRequest(
            conversation_id="test", content="next", history=history, model_config=personal,
        ))
        args, first = run_model.call_args
        assert first["model_config"] == personal
        assert first["resume"] is False
        assert first["session_id"] != default_session
        assert "previous reply" in args[0]

        await chat_service.respond(chat_service.ChatRequest(
            conversation_id="test", content="again", model_config=personal,
        ))
        resumed = run_model.call_args.kwargs
        assert resumed["resume"] is True
        assert resumed["session_id"] == first["session_id"]

        await chat_service.respond(chat_service.ChatRequest(
            conversation_id="test", content="use default", model_config={},
        ))
        cleared = run_model.call_args.kwargs
        assert cleared["model_config"] == {}
        assert cleared["resume"] is False
        assert cleared["session_id"] != first["session_id"]

    asyncio.run(exercise())
