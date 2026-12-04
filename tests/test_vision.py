import asyncio
from functools import partial

import httpx
import pytest

from redaction_mcp.vision import VisionConfig, ask_vision


def test_vision_deadline_cancels_stalled_request(monkeypatch):
    cancelled = False

    async def stalled_request(request):
        nonlocal cancelled
        try:
            await asyncio.Future()
        finally:
            cancelled = True

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(stalled_request))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    config = VisionConfig("http://offline/openai", "test", "test", 100, .05, True, "none")

    with pytest.raises(TimeoutError):
        asyncio.run(ask_vision(
            config, b"synthetic-image", "test", mime_type="image/jpeg",
            operation="test", response_schema={}, token_scope="test",
        ))

    assert cancelled
