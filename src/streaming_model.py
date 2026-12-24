"""ChatOpenAI over a streaming connection, with whole-response semantics.

A proxy in front of the endpoint (Cloudflare) drops a request with HTTP 524 when
the origin sends no byte for about 100 seconds. Without streaming, the first byte
comes when the whole completion is ready, so every long answer fails, and
fails again on each retry. Streaming keeps the connection busy.

The agent still consumes whole messages only: the chunks of a response are held
back until the response is complete. A connection that drops half-way therefore
never yields a truncated tool call; the request is sent again instead.
"""

import time

import httpx
import openai
from langchain_openai import ChatOpenAI

# Seconds to wait before each new attempt. Together about 18 minutes, which
# outlasts the endpoint outages seen in the benchmark logs (a few minutes each).
RETRY_DELAYS = (5, 15, 30, 60, 120, 240, 300, 300)


class IncompleteStreamError(RuntimeError):
    """The stream ended without a finish reason: the response was cut off."""


def is_transient(exc: Exception) -> bool:
    """Whether the failure says something about the connection, not the request."""
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code >= 500 or exc.status_code == 429
    if isinstance(exc, (openai.APIConnectionError, httpx.TransportError, IncompleteStreamError)):
        return True
    # An error event inside a stream arrives as a bare APIError with no status.
    # Subclasses (context overflow, ...) are verdicts on the request itself.
    return type(exc) is openai.APIError


class BufferedStreamingChatOpenAI(ChatOpenAI):
    """Streams on the wire, returns complete responses, resends dropped ones."""

    def _stream(self, *args, **kwargs):
        for delay in (*RETRY_DELAYS, None):
            try:
                chunks = list(super()._stream(*args, **kwargs))
                if not any((c.generation_info or {}).get("finish_reason") for c in chunks):
                    raise IncompleteStreamError("Connection error: stream ended early")
                break
            except Exception as exc:  # noqa: BLE001 — re-raised unless transient
                if delay is None or not is_transient(exc):
                    raise
                print(f"llm: {type(exc).__name__}, retrying in {delay}s", flush=True)
                time.sleep(delay)
        yield from chunks
