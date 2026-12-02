"""End-to-end agent discovery and artifact transfer against the real MCP server."""
import asyncio
import json
from pathlib import Path

from redaction_mcp import server
from test_pdf_redaction import prepared, source_pdf  # noqa: F401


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
        tool = next(t for t in self.all_tools() if t.name == redaction_name)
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
                tool = next(t for t in runtime.all_tools() if t.name == redaction_name)
                assert set(tool.args) == {"path", "output_path", "password"}
                assert tool.args_schema["required"] == ["path"]

            params_a, params_b, renewed = [{"guid": guid} for guid in sessions]
            thread_a = (await client.post("/v1/threads", params=params_a)).json()["thread_id"]
            thread_b = (await client.post("/v1/threads", params=params_b)).json()["thread_id"]
            response = await client.post(f"/v1/threads/{thread_a}/messages", params=params_a, json=message)
            assert response.status_code == 200
            artifact = json.loads(response.json()["reply"])
            assert artifact["output_path"] == destination
            assert artifact["artifact_created"]
            assert destination in artifact["message_to_user"]
            assert workspace_calls == [params_a["guid"]] * 3

            accepted = await client.post(f"/v1/threads/{thread_b}/runs", params=params_b, json=message)
            assert accepted.status_code == 202
            await agent_main.RUN_TASKS[accepted.json()["run_id"]]
            assert workspace_calls[-3:] == [params_b["guid"]] * 3
            assert second.workspace.resolve_path(destination).read_bytes().startswith(b"%PDF-")

            repeat = await client.post(f"/v1/threads/{thread_a}/messages", params=renewed, json=message)
            repeat_path = json.loads(repeat.json()["reply"])["output_path"]
            assert repeat_path != destination
            assert first.workspace.resolve_path(repeat_path).is_file()
            assert not second.workspace.resolve_path(repeat_path).exists()
            assert workspace_calls[-3:] == [renewed["guid"]] * 3
            assert vision.await_count == 3

            by_default = await client.post(f"/v1/threads/{thread_a}/messages", params=renewed, json={
                "message": json.dumps({"path": source}),
            })
            default_artifact = json.loads(by_default.json()["reply"])
            assert default_artifact["output_path"] == "/exports/document_redacted_review_required.pdf"
            assert first.workspace.resolve_path(default_artifact["output_path"]).is_file()

            trusted = next(t for t in first.all_tools() if t.name == "trusted_identity")
            ordinary = next(t for t in first.all_tools() if t.name == "ordinary_tool")
            assert "guid" not in trusted.args
            assert "requires an authenticated user session" in await trusted.ainvoke({})
            with mcp_user_session(params_a["guid"]):
                assert "[redacted]" in str(await trusted.ainvoke({"guid": "forged"}))
                assert "no guid" in str(await ordinary.ainvoke({}))

    asyncio.run(run())
