"""Vision inference for redaction through the Bifrost chat API."""
import asyncio
import base64
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


class VisionResponseTruncated(ValueError):
    def __init__(self, operation: str, partial_content: str):
        super().__init__(f"Vision response truncated: {operation}")
        self.partial_content = partial_content


@dataclass(frozen=True)
class VisionConfig:
    base_url: str
    api_key: str
    model: str
    max_tokens: int
    timeout: float
    verify_tls: bool
    thinking_control: str

    @classmethod
    def from_env(cls):
        config = cls(
            os.environ["REDACTION_BIFROST_URL"].rstrip("/"),
            os.environ["REDACTION_BIFROST_KEY"],
            os.environ["REDACTION_BIFROST_MODEL"],
            int(os.getenv("REDACTION_MAX_OUTPUT_TOKENS", "4096")),
            float(os.getenv("REDACTION_VISION_TIMEOUT", "35")),
            os.getenv("REDACTION_VERIFY_TLS", "true").lower() != "false",
            os.getenv("REDACTION_THINKING_CONTROL", "chat_template_kwargs"),
        )
        if config.thinking_control not in {"chat_template_kwargs", "reasoning_effort", "none"}:
            raise ValueError("Invalid REDACTION_THINKING_CONTROL")
        return config


async def ask_vision(provider, image_content, prompt, *, mime_type, operation, response_schema, token_scope):
    encoded = base64.b64encode(image_content).decode("ascii")
    body = {
        "model": provider.model,
        "max_completion_tokens": provider.max_tokens,
        "temperature": 0,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
        ]}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": token_scope, "strict": True, "schema": response_schema},
        },
    }
    if provider.thinking_control == "reasoning_effort":
        body["reasoning_effort"] = "none"
    elif provider.thinking_control == "chat_template_kwargs":
        template = {"chat_template_kwargs": {"enable_thinking": False}}
        if urlsplit(provider.base_url).path.endswith("/openai"):
            body["extra_params"] = template
        else:
            body.update(template)
    headers = {
        "Authorization": f"Bearer {provider.api_key}",
        "x-bf-vk": provider.api_key,
        "x-bf-passthrough-extra-params": "true",
        "x-bf-mcp-include-tools": "",
        "x-bf-mcp-include-clients": "",
    }
    async with asyncio.timeout(provider.timeout), httpx.AsyncClient(verify=provider.verify_tls, timeout=provider.timeout) as client:
        response = await client.post(f"{provider.base_url}/chat/completions", json=body, headers=headers)
        response.raise_for_status()
    choice = response.json()["choices"][0]
    message = choice["message"]
    content = message.get("content") or ""
    if choice.get("finish_reason") in {"length", "max_tokens"}:
        raise VisionResponseTruncated(operation, content)
    if choice.get("finish_reason") not in {None, "stop"} or message.get("tool_calls") or not content.strip():
        raise ValueError(f"Unusable vision response: {operation}")
    return content
