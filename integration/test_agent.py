"""End-to-end agent discovery and artifact transfer against the real MCP server."""
import asyncio
import json
from pathlib import Path

from redaction_mcp import server
from test_pdf_redaction import prepared, source_pdf  # noqa: F401


def test_runtime_discovers_remote_redaction_and_imports_pdf(prepared, monkeypatch):
    import httpx

    from agent_api.config import load_config
    from agent_api.runtime import AgentRuntime

    workspace, _ = prepared
    from agent_api.workspace import WorkspaceManager

    workspace = WorkspaceManager(workspace)
    workspace.ensure_layout()
    workspace.write_bytes('/uploads/document.pdf', source_pdf('scan'))
    transfer_root = workspace.root.parent / 'transfer'
    cfg = load_config(Path(__file__).resolve().parents[2] / 'agent_v6_deep/config/providers.yaml', env={
        'ACTIVE_PROVIDER': 'bifrost',
        'OPENAI_API_KEY': 'offline',
        'BIFROST_MCP_ENABLED': 'true',
        'BIFROST_MCP_URL': 'http://localhost:8092/mcp',
        'WORKSPACE_ROOT': str(workspace.root),
        'AGENT_DATA_ROOT': str(workspace.root.parent / 'data'),
    })
    app = server.mcp.streamable_http_app()
    transport = httpx.ASGITransport(app=app)

    async def perform_request(self, request):
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', perform_request)

    async def run():
        async with app.router.lifespan_context(app):
            runtime = AgentRuntime.create(cfg)
            await runtime.initialize_mcp()
            (tool,) = [t for t in runtime.all_tools() if t.name == 'redact_pdf_personal_data']
            assert 'transfer_id' not in tool.args
            first = json.loads(await tool.ainvoke({'path': '/uploads/document.pdf'}))
            second = json.loads(await tool.ainvoke({'path': '/uploads/document.pdf'}))
            assert first['output_path'] != second['output_path']
            for result in (first, second):
                assert result['status'] == 'review_required'
                assert result['redaction_regions'] == 1
                assert workspace.resolve_path(result['output_path']).read_bytes().startswith(b'%PDF-')
            assert not list(transfer_root.iterdir())

    asyncio.run(run())
