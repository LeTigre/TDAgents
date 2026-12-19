import asyncio
import json


def test_tools_listed_and_callable():
    import tdagents.mcp_server as m

    async def go():
        names = {t.name for t in await m.mcp.list_tools()}
        assert {"compile_and_read_game_data", "edit_game_data", "playtest", "run_unity_tests"} <= names
        r = await m.mcp.call_tool("compile_and_read_game_data", {})
        text = r.content[0].text if hasattr(r, "content") else str(r)
        assert json.loads(text)["ok"]
    asyncio.run(go())


def test_roles_see_only_their_mcp_tools():
    import tdagents.mcp_server as m
    import tdagents.art_server as a
    import tdagents.memory_server as mm
    from tdagents.agents import MCP, ROLE_TOOLS, disallowed_mcp, mcp_name

    names = {mcp_name(t.name) for srv in (m, a, mm) for t in asyncio.run(srv.mcp.list_tools())}
    for role, (_, own) in ROLE_TOOLS.items():
        hidden = set(disallowed_mcp(role))
        mine = {mcp_name(t) for t in own}
        assert not hidden & mine
        assert hidden | mine == names, role  # every server tool is either allowed or hidden
    assert MCP + "playtest" in disallowed_mcp("coder")
    assert MCP + "edit_game_data" in disallowed_mcp("qa")
    assert "mcp__art__generate_image" in disallowed_mcp("coder")
    assert "mcp__art__generate_image" not in disallowed_mcp("artist")
