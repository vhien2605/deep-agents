"""Tests for src/streaming_model.py — whole responses over a streaming connection."""

import httpx
import openai
import pytest
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI

from src import streaming_model
from src.streaming_model import BufferedStreamingChatOpenAI, IncompleteStreamError

REQUEST = httpx.Request("POST", "http://endpoint/v1")


def status_error(code):
    return openai.APIStatusError(
        f"Error code: {code}", response=httpx.Response(code, request=REQUEST), body=None
    )


def chunk(text, finish=None, usage=None):
    info = {"finish_reason": finish, "model_name": "m"} if finish else {}
    return ChatGenerationChunk(
        message=AIMessageChunk(content=text, usage_metadata=usage, response_metadata=info),
        generation_info=info,
    )


WHOLE = [
    chunk("ab"),
    chunk("cd", "stop", {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}),
]


@pytest.fixture
def script(monkeypatch):
    """Replace the network: each attempt plays the next item (chunks, then an error)."""
    attempts, sleeps = [], []

    def fake_stream(self, *args, **kwargs):
        for item in attempts.pop(0):
            if isinstance(item, Exception):
                raise item
            yield item

    monkeypatch.setattr(ChatOpenAI, "_stream", fake_stream)
    monkeypatch.setattr(streaming_model.time, "sleep", sleeps.append)
    return attempts, sleeps


def model():
    return BufferedStreamingChatOpenAI(
        model="m", base_url="http://endpoint/v1", api_key="k", streaming=True, stream_usage=True
    )


@pytest.mark.parametrize("failure", [
    [status_error(524)],
    [chunk("ab"), openai.APIConnectionError(request=REQUEST)],
    [chunk("ab"), httpx.RemoteProtocolError("peer closed connection")],
    [chunk("ab"), openai.APIError("stream error", request=REQUEST, body=None)],
    [chunk("ab")],
])
def test_a_dropped_response_is_sent_again_and_counted_once(script, failure):
    attempts, sleeps = script
    attempts += [failure, WHOLE]
    usage = UsageMetadataCallbackHandler()
    message = model().invoke("hi", config={"callbacks": [usage]})
    assert message.content == "abcd"
    assert sleeps == [streaming_model.RETRY_DELAYS[0]]
    assert [u["total_tokens"] for u in usage.usage_metadata.values()] == [5]


def test_a_rejected_request_is_not_retried(script):
    attempts, sleeps = script
    attempts.append([status_error(400)])
    with pytest.raises(openai.APIStatusError):
        model().invoke("hi")
    assert sleeps == []


def test_retries_are_bounded(script):
    attempts, sleeps = script
    attempts += [[chunk("ab")] for _ in range(20)]
    with pytest.raises(IncompleteStreamError):
        model().invoke("hi")
    assert tuple(sleeps) == streaming_model.RETRY_DELAYS
