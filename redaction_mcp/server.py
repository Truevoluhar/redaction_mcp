"""Streamable HTTP MCP for PDF redaction."""
import asyncio
import logging
import os
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from redaction_mcp.engine import MAX_PDF_BYTES, RedactionError, redact_pdf
from redaction_mcp.vision import VisionConfig

LOGGER = logging.getLogger(__name__)
mcp = FastMCP(
    "pdf-redaction", host="0.0.0.0", port=8092, stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(
        allowed_hosts=os.getenv(
            "REDACTION_MCP_ALLOWED_HOSTS", "redaction-mcp:*,localhost:*,127.0.0.1:*",
        ).split(","),
    ),
)
_render_lock = asyncio.Lock()


@mcp.tool()
async def redact_pdf_personal_data(transfer_id: str, password: str | None = None) -> dict:
    """Redact a staged scanned or electronic PDF and produce a copy for human review."""
    if not re.fullmatch(r"[a-f0-9]{32}", transfer_id):
        return {"error": "Invalid PDF transfer identifier."}
    root = Path(os.getenv("REDACTION_TRANSFER_DIR", "/var/spool/redaction"))
    folder = root / transfer_id
    source = folder / "input.pdf"
    destination = folder / "result.pdf"
    try:
        # Atomic claim prevents overlapping calls for the same transfer.
        (folder / "started").mkdir()
        async with _render_lock:
            with source.open("rb") as stream:
                content = stream.read(MAX_PDF_BYTES + 1)
            output, result = await redact_pdf(content, VisionConfig.from_env(), password=password)
            with destination.open("xb") as stream:
                stream.write(output)
        return result
    except RedactionError as exc:
        return {"error": str(exc)}
    except FileNotFoundError:
        return {"error": "PDF transfer is unavailable. Check the shared redaction volume."}
    except FileExistsError:
        return {"error": "PDF transfer has already been processed or is running."}
    except Exception as exc:
        LOGGER.error("PDF redaction failed: %s", type(exc).__name__)
        return {"error": "PDF redaction failed in the MCP service. Check the service logs."}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    mcp.run(transport="streamable-http")
