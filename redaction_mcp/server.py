"""Streamable HTTP MCP for PDF redaction."""
import asyncio
import logging
import os
from pathlib import PurePosixPath

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from redaction_mcp.engine import RedactionError, redact_pdf
from redaction_mcp.vision import VisionConfig
from redaction_mcp.workspace import WorkspaceTransfer

LOGGER = logging.getLogger(__name__)
mcp = FastMCP(
    "pdf-redaction", host=os.getenv("REDACTION_MCP_HOST", "0.0.0.0"),
    port=8092, stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(
        allowed_hosts=os.getenv(
            "REDACTION_MCP_ALLOWED_HOSTS", "redaction-mcp:*,localhost:*,127.0.0.1:*",
        ).split(","),
    ),
)
_render_lock = asyncio.Lock()


def review_summary(path: str, result: dict) -> str:
    lines = [
        f"Ustvarjena je nepotrjena kopija PDF za pregled: `{path}`.",
        f"Samodejno dodanih prekritij: {result['redaction_regions']}.",
    ]
    if result["withheld_pages"]:
        lines.append("V celoti skrite strani: " + ", ".join(map(str, result["withheld_pages"])) + ".")
    if result["incomplete_pages"]:
        lines.append("Nepopolno obdelane strani: " + ", ".join(map(str, result["incomplete_pages"])) + ".")
    if result["pages_without_redactions"]:
        lines.append("Strani brez samodejnih prekritij: " + ", ".join(map(str, result["pages_without_redactions"])) + ".")
    truncated = [str(page["page"]) for page in result["page_results"] if "vision_response_truncated" in page["issues"]]
    if truncated:
        lines.append("Odgovor vizualnega modela je dosegel izhodno omejitev na straneh " + ", ".join(truncated) + ".")
    lines.append("Dokument lahko še vsebuje osebne podatke. Pred deljenjem preglejte vse strani.")
    return "\n".join(lines)


@mcp.tool()
async def redact_pdf_personal_data(
    path: str,
    guid: str,
    output_path: str | None = None,
    password: str | None = None,
) -> dict:
    """Redact personal data from a PDF in the user's workspace and write a review copy.

    Use this directly for scanned, electronic or mixed PDFs. A text layer or
    prior inspection is unnecessary. Supply the workspace path as path and
    optionally an output_path under /exports and the encrypted PDF's password.
    Report the returned output_path and review summary even for partial results.
    Never report detected personal values or the password.
    """
    try:
        source = PurePosixPath("/" + path.lstrip("/"))
        if source == PurePosixPath("/") or ".." in source.parts:
            raise RedactionError("Invalid workspace input path.")
        destination = PurePosixPath("/" + (output_path or f"/exports/{source.stem}_redacted_review_required.pdf").lstrip("/"))
        if destination.parts[:2] != ("/", "exports") or ".." in destination.parts or destination.suffix.lower() != ".pdf":
            raise RedactionError("Use a PDF destination under /exports/.")
        if not guid:
            raise RedactionError("Workspace redaction requires an authenticated user session.")

        async with _render_lock, httpx.AsyncClient(timeout=90, trust_env=False) as client:
            transfer = WorkspaceTransfer(client, guid)
            content = await transfer.read_pdf(source.as_posix())
            output, result = await redact_pdf(
                content, VisionConfig.from_env(), password=password,
                uncertain_page_policy=os.getenv("REDACTION_UNCERTAIN_PAGE_POLICY", "withhold"),
            )
            saved = await transfer.save_pdf(destination, output)
        return {
            **result,
            "input_path": source.as_posix(),
            "output_path": saved,
            "artifact_created": True,
            "final_pdf_created": True,
            "message_to_user": review_summary(saved, result),
        }
    except RedactionError as exc:
        return {"artifact_created": False, "error": str(exc)}
    except Exception as exc:
        LOGGER.error("Workspace PDF redaction failed: %s", type(exc).__name__)
        return {"artifact_created": False, "error": "PDF redaction failed in the MCP service. Check the service logs."}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # Workspace API places its session credential in the query string.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run(transport="streamable-http")
