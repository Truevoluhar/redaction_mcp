"""Read and export a PDF through the user's existing Workspace API session."""

import os
from pathlib import PurePosixPath
from urllib.parse import quote

import httpx

from redaction_mcp.engine import MAX_PDF_BYTES, RedactionError

MAX_EXPORT_BYTES = 8 * MAX_PDF_BYTES


class WorkspaceTransfer:
    def __init__(self, client: httpx.AsyncClient, guid: str):
        self.client = client
        self.url = os.getenv("REDACTION_WORKSPACE_API_URL", "").rstrip("/")
        if not self.url:
            raise RedactionError("Workspace API URL must be configured on the redaction MCP.")
        self.params = {"guid": guid}

    async def read_pdf(self, path: str) -> bytes:
        url = f"{self.url}/v1/files/{quote(path.lstrip('/'))}"
        try:
            async with self.client.stream("GET", url, params=self.params) as response:
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                    if len(content) + len(chunk) > MAX_PDF_BYTES:
                        raise RedactionError("Workspace PDF exceeds the input limit.")
                    content.extend(chunk)
                return bytes(content)
        except httpx.HTTPStatusError as exc:
            raise RedactionError(f"Workspace API rejected the PDF read (HTTP {exc.response.status_code}).") from exc
        except httpx.RequestError as exc:
            raise RedactionError("Could not reach Workspace API to read the PDF.") from exc

    async def save_pdf(self, destination: PurePosixPath, content: bytes) -> str:
        if len(content) > MAX_EXPORT_BYTES:
            raise RedactionError("PDF exceeds the export limit.")
        try:
            response = await self.client.post(
                f"{self.url}/v1/files",
                params=self.params,
                files={"file": (destination.name, content, "application/pdf")},
                data={"destination": destination.parent.as_posix()},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RedactionError(f"Workspace API rejected the PDF export (HTTP {exc.response.status_code}).") from exc
        except httpx.RequestError as exc:
            raise RedactionError("Could not reach Workspace API to save the PDF.") from exc

        path = response.json().get("path")
        if path != destination.as_posix():
            raise RedactionError("Workspace API did not confirm the requested PDF export.")
        return path
