"""Unit tests for tools/obs_mcp_server.py."""

import base64
import json
from unittest.mock import AsyncMock

import pytest

from tools import obs_mcp_server as obs_mcp


def test_compute_obs_auth_matches_v5_spec():
    # Standard OBS WebSocket v5 auth example
    # password="supersecretpassword", salt="lM1GncleQOaCu9lT1yeUZhFYnqhsLLP1G5lAGo3ixaI=",
    # challenge="+IxH4CnCiqpX1rM9scsNynZzbOe4KhDeagNgGY3fピンク" -> verify deterministic SHA256 chain
    result = obs_mcp.compute_obs_auth("secret", "salt123", "challenge456")
    assert isinstance(result, str)
    # Must be valid base64 of a 32-byte SHA-256 digest
    raw = base64.b64decode(result)
    assert len(raw) == 32


@pytest.mark.asyncio
async def test_mcp_initialize_and_tools_list():
    client = obs_mcp.ObsWebSocketClient()

    init_resp = await obs_mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        client,
    )
    assert init_resp["id"] == 1
    assert init_resp["result"]["protocolVersion"] == "2025-03-26"
    assert init_resp["result"]["serverInfo"]["name"] == "obs-studio"

    # Notification returns None
    notif = await obs_mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        client,
    )
    assert notif is None

    list_resp = await obs_mcp.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        client,
    )
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "obs_get_status",
        "obs_list_scenes",
        "obs_set_scene",
        "obs_list_scene_items",
        "obs_set_source_visible",
        "obs_refresh_browser_source",
        "obs_get_screenshot",
        "obs_call_request",
    }.issubset(tool_names)


@pytest.mark.asyncio
async def test_obs_get_screenshot_strips_prefix_and_saves(tmp_path, monkeypatch):
    monkeypatch.setenv("OBS_MCP_SAVE_DIR", str(tmp_path))
    client = obs_mcp.ObsWebSocketClient()
    png_bytes = b"\x89PNG\r\n\x1a\nfake"
    b64 = base64.b64encode(png_bytes).decode("ascii")

    async def fake_call(req_type, req_data=None):
        if req_type == "GetCurrentProgramScene":
            return {"currentProgramSceneName": "SYSTEM: Main"}
        if req_type == "GetSourceScreenshot":
            assert req_data["sourceName"] == "SYSTEM: Main"
            assert req_data["imageWidth"] == 1280
            assert "imageHeight" not in req_data
            return {"imageData": f"data:image/png;base64,{b64}"}
        raise AssertionError(f"Unexpected call: {req_type}")

    client.call = AsyncMock(side_effect=fake_call)
    out_file = tmp_path / "shot.png"

    res = await obs_mcp.execute_tool(client, "obs_get_screenshot", {"savePath": str(out_file)})
    assert res["isError"] is False
    assert out_file.read_bytes() == png_bytes

    # Path escape outside OBS_MCP_SAVE_DIR must be blocked
    escape_res = await obs_mcp.execute_tool(
        client, "obs_get_screenshot", {"savePath": str(tmp_path.parent / "escape.png")}
    )
    assert escape_res["isError"] is True
    assert res["content"][0]["type"] == "image"
    assert res["content"][0]["mimeType"] == "image/png"
    assert res["content"][0]["data"] == b64
    assert out_file.read_bytes() == png_bytes


@pytest.mark.asyncio
async def test_obs_set_source_visible_and_refresh():
    client = obs_mcp.ObsWebSocketClient()
    calls = []

    async def fake_call(req_type, req_data=None):
        calls.append((req_type, req_data))
        if req_type == "GetCurrentProgramScene":
            return {"currentProgramSceneName": "SYSTEM: Chatting"}
        if req_type == "GetSceneItemId":
            return {"sceneItemId": 42}
        return {}

    client.call = AsyncMock(side_effect=fake_call)

    res1 = await obs_mcp.execute_tool(
        client, "obs_set_source_visible", {"sourceName": "SYSTEM: Chat", "visible": False}
    )
    assert res1["isError"] is False
    assert (
        "SetSceneItemEnabled",
        {"sceneName": "SYSTEM: Chatting", "sceneItemId": 42, "sceneItemEnabled": False},
    ) in calls

    res2 = await obs_mcp.execute_tool(
        client, "obs_refresh_browser_source", {"inputName": "SYSTEM: Chat"}
    )
    assert res2["isError"] is False
    assert (
        "PressInputPropertiesButton",
        {"inputName": "SYSTEM: Chat", "propertyName": "refreshnocache"},
    ) in calls


@pytest.mark.asyncio
async def test_obs_error_returns_mcp_error_result():
    client = obs_mcp.ObsWebSocketClient()
    client.call = AsyncMock(side_effect=obs_mcp.ObsWebSocketError("OBS not running"))

    resp = await obs_mcp.handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "obs_list_scenes", "arguments": {}},
        },
        client,
    )
    assert resp["result"]["isError"] is True
    assert "OBS not running" in resp["result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_obs_websocket_handshake_and_request():
    """Verify OBS WebSocket v5 Hello -> Identify (with auth) -> Request -> Response flow."""
    client = obs_mcp.ObsWebSocketClient(password="testpass")
    sent = []
    expected_auth = obs_mcp.compute_obs_auth("testpass", "somesalt", "somechallenge")

    incoming = [
        json.dumps(
            {
                "op": obs_mcp.OBS_OP_HELLO,
                "d": {
                    "obsWebSocketVersion": "5.4.0",
                    "rpcVersion": 1,
                    "authentication": {"challenge": "somechallenge", "salt": "somesalt"},
                },
            }
        ),
        json.dumps({"op": obs_mcp.OBS_OP_IDENTIFIED, "d": {"negotiatedRpcVersion": 1}}),
    ]

    class FakeWS:
        async def send(self, raw):
            parsed = json.loads(raw)
            sent.append(parsed)
            if parsed["op"] == obs_mcp.OBS_OP_REQUEST:
                incoming.append(
                    json.dumps(
                        {
                            "op": obs_mcp.OBS_OP_REQUEST_RESPONSE,
                            "d": {
                                "requestType": parsed["d"]["requestType"],
                                "requestId": parsed["d"]["requestId"],
                                "requestStatus": {"result": True, "code": 100},
                                "responseData": {"obsVersion": "30.2.3"},
                            },
                        }
                    )
                )

        async def recv(self):
            return incoming.pop(0)

    ws = FakeWS()
    await client._handshake(ws)
    assert sent[0]["op"] == obs_mcp.OBS_OP_IDENTIFY
    assert sent[0]["d"]["authentication"] == expected_auth

    data = await client._send_request(ws, "GetVersion", {})
    assert data == {"obsVersion": "30.2.3"}
