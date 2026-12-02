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


def test_workspace_redaction_preserves_user_isolation(prepared, monkeypatch):
    from uuid import uuid4

    import httpx

    from agent_api import main as agent_main
    from agent_api.config import load_config
    from agent_api.mcp_user_guid import mcp_user_session
    from agent_api.runtime import AgentRuntime
    from shared.auth.dependencies import get_repository
    from shared.auth.models import CurrentUser
    from workspace_api.main import app as workspace_app

    workspace, vision = prepared
    monkeypatch.delenv("REDACTION_TRANSFER_DIR")
    monkeypatch.setenv("USER_DATA_ROOT", str(workspace / "users"))
    monkeypatch.setenv("AUTH_MODE", "local")
    monkeypatch.setenv("REDACTION_WORKSPACE_API_URL", "http://workspace:8090")
    redaction_name = "redaction_mcp-redact_pdf_personal_data"
    monkeypatch.setenv("MCP_FORWARD_USER_GUID_TOOLS", f"{redaction_name},trusted_identity")
    cfg = load_config(Path(__file__).resolve().parents[2] / "agent_v6_deep/config/providers.yaml", env={
        "ACTIVE_PROVIDER": "bifrost",
        "OPENAI_API_KEY": "offline",
        "BIFROST_MCP_ENABLED": "true",
        "BIFROST_MCP_URL": "http://localhost:8092/mcp",
    })
    mcp = server.FastMCP("workspace-test", stateless_http=True, json_response=True)
    mcp.add_tool(server.redact_pdf_personal_data, name=redaction_name)

    @mcp.tool()
    async def trusted_identity(guid: str) -> str:
        return guid

    @mcp.tool()
    async def ordinary_tool(guid: str | None = None) -> str:
        return guid or "no guid"

    mcp_app = mcp.streamable_http_app()
    transports = {
        "localhost": httpx.ASGITransport(app=mcp_app),
        "workspace": httpx.ASGITransport(app=workspace_app),
        "agent": httpx.ASGITransport(app=agent_main.app),
    }
    workspace_calls = []

    async def perform_request(self, request):
        if request.url.host == "workspace":
            workspace_calls.append(request.url.params.get("guid"))
        return await transports[request.url.host].handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", perform_request)
    user_a = CurrentUser(uuid4(), "alice", "user")
    user_b = CurrentUser(uuid4(), "bob", "user")
    sessions = {"session-A-abc123": user_a, "session-B-abc123": user_b, "session-A-new456": user_a}

    class Repository:
        def resolve_local(self, guid):
            return sessions.get(guid)

    for app in (agent_main.app, workspace_app):
        monkeypatch.setitem(app.dependency_overrides, get_repository, Repository)
    runtimes = {user.user_id: AgentRuntime.create(cfg, user.user_id) for user in (user_a, user_b)}
    monkeypatch.setattr(agent_main, "get_runtime", lambda user: runtimes[user.user_id])

    async def fake_agent_invoke(self, **kwargs):
        tool = next(t for t in self.all_tools() if t.name == "redact_pdf_personal_data")
        return {"output": await tool.ainvoke(json.loads(kwargs["message"]))}

    monkeypatch.setattr(AgentRuntime, "invoke", fake_agent_invoke)

    async def run():
        source = "/uploads/document.pdf"
        destination = "/exports/document.pdf"
        first, second = runtimes.values()
        first.workspace.write_bytes(source, source_pdf("scan"))
        second.workspace.write_bytes(source, source_pdf("electronic"))
        message = {"message": json.dumps({"path": source, "output_path": destination})}

        async with mcp_app.router.lifespan_context(mcp_app), httpx.AsyncClient(base_url="http://agent") as client:
            for runtime in (first, second):
                await runtime.initialize_mcp()
                tool = next(t for t in runtime.all_tools() if t.name == "redact_pdf_personal_data")
                assert set(tool.args) == {"path", "output_path", "password"}

            params_a, params_b, renewed = [{"guid": guid} for guid in sessions]
            thread_a = (await client.post("/v1/threads", params=params_a)).json()["thread_id"]
            thread_b = (await client.post("/v1/threads", params=params_b)).json()["thread_id"]
            response = await client.post(f"/v1/threads/{thread_a}/messages", params=params_a, json=message)
            assert response.status_code == 200
            assert json.loads(response.json()["reply"])["output_path"] == destination
            assert workspace_calls == [params_a["guid"]] * 2

            accepted = await client.post(f"/v1/threads/{thread_b}/runs", params=params_b, json=message)
            assert accepted.status_code == 202
            await agent_main.RUN_TASKS[accepted.json()["run_id"]]
            assert workspace_calls[-2:] == [params_b["guid"]] * 2
            assert second.workspace.resolve_path(destination).read_bytes().startswith(b"%PDF-")

            repeat = await client.post(f"/v1/threads/{thread_a}/messages", params=renewed, json=message)
            repeat_path = json.loads(repeat.json()["reply"])["output_path"]
            assert repeat_path != destination
            assert first.workspace.resolve_path(repeat_path).is_file()
            assert not second.workspace.resolve_path(repeat_path).exists()
            assert workspace_calls[-2:] == [renewed["guid"]] * 2
            assert vision.await_count == 3

            trusted = next(t for t in first.all_tools() if t.name == "trusted_identity")
            ordinary = next(t for t in first.all_tools() if t.name == "ordinary_tool")
            assert "guid" not in trusted.args
            assert "requires an authenticated user session" in await trusted.ainvoke({})
            with mcp_user_session(params_a["guid"]):
                assert "[redacted]" in str(await trusted.ainvoke({"guid": "forged"}))
                assert "no guid" in str(await ordinary.ainvoke({}))

    asyncio.run(run())
