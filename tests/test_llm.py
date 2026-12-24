"""Tests for src/llm.py — one chat model per configured provider."""

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from src import config as config_module
from src.agent import create_cpp_unittest_agent
from src.llm import build_chat_model


@pytest.fixture
def project(tmp_path):
    (tmp_path / "main.cpp").write_text("int main() { return 0; }\n")
    return tmp_path


def _configure(monkeypatch, provider, base_url=""):
    monkeypatch.setattr(config_module, "LLM_PROVIDER", provider)
    monkeypatch.setattr(config_module, "LLM_MODEL", "test-model")
    monkeypatch.setattr(config_module, "LLM_BASE_URL", base_url)
    monkeypatch.setattr(config_module, "LLM_API_KEY", "secret")
    monkeypatch.setattr(config_module, "LLM_TEMPERATURE", 0.0)
    monkeypatch.setattr(config_module, "LLM_STREAMING", False)
    monkeypatch.setattr(config_module, "LLM_VERIFY_SSL", True)


def _capture(monkeypatch, module, name):
    built = {}

    def fake(**kwargs):
        built.update(kwargs)
        return FakeListChatModel(responses=["x"])

    monkeypatch.setattr(module, name, fake)
    return built


def test_openai_compatible_endpoint(monkeypatch):
    import langchain_openai

    _configure(monkeypatch, "openai", "http://endpoint/v1")
    built = _capture(monkeypatch, langchain_openai, "ChatOpenAI")
    build_chat_model()
    assert built["model"] == "test-model"
    assert built["base_url"] == "http://endpoint/v1"
    assert built["temperature"] == config_module.LLM_TEMPERATURE
    assert built["timeout"] == config_module.LLM_TIMEOUT_SECONDS
    assert built["n"] == 1
    assert built["disable_streaming"] is True
    # No max_tokens: a long test file is never truncated mid-file.
    assert "max_tokens" not in built


def test_temperature_none_is_not_sent(monkeypatch):
    """Newer Claude models reject any temperature, so None must omit it."""
    import langchain_anthropic

    _configure(monkeypatch, "anthropic")
    monkeypatch.setattr(config_module, "LLM_TEMPERATURE", None)
    built = _capture(monkeypatch, langchain_anthropic, "ChatAnthropic")
    build_chat_model()
    assert "temperature" not in built



def test_openrouter_defaults_its_base_url(monkeypatch):
    import langchain_openai

    _configure(monkeypatch, "openrouter")
    built = _capture(monkeypatch, langchain_openai, "ChatOpenAI")
    build_chat_model()
    assert built["base_url"] == config_module.OPENROUTER_BASE_URL


def test_anthropic_uses_claude_client(monkeypatch):
    import langchain_anthropic

    _configure(monkeypatch, "anthropic")
    built = _capture(monkeypatch, langchain_anthropic, "ChatAnthropic")
    build_chat_model()
    assert built["model"] == "test-model"
    assert "base_url" not in built
    assert built["max_tokens"] > 0


def test_incomplete_llm_config_fails_fast(project, monkeypatch):
    _configure(monkeypatch, "openai", "")
    with pytest.raises(RuntimeError, match="Missing LLM_BASE_URL"):
        create_cpp_unittest_agent(project)


def test_unknown_provider_fails_fast(monkeypatch):
    _configure(monkeypatch, "gemini")
    with pytest.raises(RuntimeError, match="Unknown LLM_PROVIDER"):
        build_chat_model()


def test_streaming_transport_is_for_the_worker_only(monkeypatch):
    """LLM_STREAMING buffers the worker's responses; the chat keeps real tokens."""
    from langchain_openai import ChatOpenAI

    from src.streaming_model import BufferedStreamingChatOpenAI

    _configure(monkeypatch, "openai", "http://endpoint/v1")
    plain = build_chat_model()
    assert type(plain) is ChatOpenAI and plain.disable_streaming is True

    monkeypatch.setattr(config_module, "LLM_STREAMING", True)
    worker = build_chat_model()
    assert isinstance(worker, BufferedStreamingChatOpenAI)
    assert worker.streaming and worker.stream_usage
    # Same provider identity, so deepagents applies the same harness profile.
    assert worker._get_ls_params()["ls_provider"] == plain._get_ls_params()["ls_provider"]

    chat = build_chat_model(streaming=True)
    assert type(chat) is ChatOpenAI and not chat.disable_streaming


@pytest.mark.parametrize("provider", ["openai", "openrouter", "anthropic"])
def test_no_provider_gets_the_unrestricted_general_purpose_subagent(project, monkeypatch, provider):
    _configure(monkeypatch, provider, "http://endpoint/v1")
    agent = create_cpp_unittest_agent(project)
    tools = agent.nodes["tools"]
    task = getattr(tools, "bound", tools).tools_by_name["task"]
    assert "- test-generator:" in task.description
    assert "- general-purpose:" not in task.description
