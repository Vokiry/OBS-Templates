#!/usr/bin/env python3
"""Lightweight MCP server (stdio JSON-RPC 2.0) for OBS Studio WebSocket v5.

Allows an AI agent to inspect OBS Studio scenes/sources, toggle visibility,
switch scenes, refresh Browser Sources, and capture live screenshots of any
scene or source via OBS's built-in WebSocket server (OBS 28+).

Environment variables:
    OBS_WS_HOST      WebSocket host (default: 127.0.0.1)
    OBS_WS_PORT      WebSocket port (default: 4455)
    OBS_WS_PASSWORD  WebSocket password (default: empty / no auth)
"""

import asyncio
import base64
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import websockets

SERVER_NAME = "obs-studio"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

OBS_OP_HELLO = 0
OBS_OP_IDENTIFY = 1
OBS_OP_IDENTIFIED = 2
OBS_OP_REQUEST = 6
OBS_OP_REQUEST_RESPONSE = 7


def compute_obs_auth(password: str, salt: str, challenge: str) -> str:
    """Compute OBS WebSocket v5 SHA-256 authentication response."""
    secret_hash = hashlib.sha256((password + salt).encode("utf-8")).digest()
    secret = base64.b64encode(secret_hash).decode("ascii")
    auth_hash = hashlib.sha256((secret + challenge).encode("utf-8")).digest()
    return base64.b64encode(auth_hash).decode("ascii")


class ObsWebSocketError(RuntimeError):
    """Raised when OBS WebSocket returns an error or cannot connect."""


class ObsWebSocketClient:
    """Minimal async OBS WebSocket v5 client (connects on demand per call)."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        password: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.host = host or os.environ.get("OBS_WS_HOST", "127.0.0.1")
        self.port = int(port if port is not None else os.environ.get("OBS_WS_PORT", "4455"))
        self.password = password if password is not None else os.environ.get("OBS_WS_PASSWORD", "")
        self.timeout = timeout

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}"

    async def call(self, request_type: str, request_data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute a single OBS WebSocket v5 request and return its responseData."""
        try:
            async with asyncio.timeout(self.timeout):
                async with websockets.connect(
                    self.url,
                    max_size=32 * 1024 * 1024,  # allow 1080p PNG screenshots
                    open_timeout=5.0,
                ) as ws:
                    await self._handshake(ws)
                    return await self._send_request(ws, request_type, request_data or {})
        except ObsWebSocketError:
            raise
        except TimeoutError as exc:
            raise ObsWebSocketError(
                f"Timed out talking to OBS WebSocket at {self.url}. Is OBS Studio running?"
            ) from exc
        except OSError as exc:
            raise ObsWebSocketError(
                f"Could not connect to OBS WebSocket at {self.url} ({exc}). "
                "Make sure OBS Studio is running and Tools -> WebSocket Server Settings is enabled."
            ) from exc
        except Exception as exc:
            raise ObsWebSocketError(f"OBS WebSocket error: {exc}") from exc

    async def _handshake(self, ws: Any) -> None:
        raw_hello = await ws.recv()
        hello = json.loads(raw_hello)
        if hello.get("op") != OBS_OP_HELLO:
            raise ObsWebSocketError(f"Expected OBS Hello (op=0), got op={hello.get('op')}")

        hello_data = hello.get("d", {})
        identify_data: dict[str, Any] = {
            "rpcVersion": 1,
            "eventSubscriptions": 0,  # no event stream needed for RPC calls
        }
        auth = hello_data.get("authentication")
        if auth:
            if not self.password:
                raise ObsWebSocketError(
                    "OBS WebSocket requires authentication, but OBS_WS_PASSWORD is not set."
                )
            identify_data["authentication"] = compute_obs_auth(
                self.password, auth["salt"], auth["challenge"]
            )

        await ws.send(json.dumps({"op": OBS_OP_IDENTIFY, "d": identify_data}))
        raw_ident = await ws.recv()
        identified = json.loads(raw_ident)
        if identified.get("op") != OBS_OP_IDENTIFIED:
            raise ObsWebSocketError(
                f"OBS WebSocket authentication failed (op={identified.get('op')}). Check OBS_WS_PASSWORD."
            )

    async def _send_request(
        self, ws: Any, request_type: str, request_data: dict[str, Any]
    ) -> dict[str, Any]:
        req_id = uuid.uuid4().hex
        payload: dict[str, Any] = {
            "op": OBS_OP_REQUEST,
            "d": {
                "requestType": request_type,
                "requestId": req_id,
            },
        }
        if request_data:
            payload["d"]["requestData"] = request_data

        await ws.send(json.dumps(payload))

        while True:
            raw_msg = await ws.recv()
            msg = json.loads(raw_msg)
            if msg.get("op") != OBS_OP_REQUEST_RESPONSE:
                continue
            data = msg.get("d", {})
            if data.get("requestId") != req_id:
                continue
            status = data.get("requestStatus", {})
            if not status.get("result", False):
                code = status.get("code")
                comment = status.get("comment") or "Unknown error"
                raise ObsWebSocketError(f"OBS request '{request_type}' failed (code {code}): {comment}")
            return data.get("responseData") or {}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "obs_get_status",
        "description": "Get OBS Studio version, active scene, and streaming/recording status.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "obs_list_scenes",
        "description": "List all OBS scenes and show which scene is currently active (Program and Preview).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "obs_set_scene",
        "description": "Switch the active OBS Program scene by name.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sceneName": {"type": "string", "description": "Exact name of the OBS scene to activate."}
            },
            "required": ["sceneName"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_list_scene_items",
        "description": "List all sources/items inside a scene, including IDs, visibility, and positions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sceneName": {
                    "type": "string",
                    "description": "Scene name. Omit to inspect the currently active Program scene.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_set_source_visible",
        "description": "Show or hide a source inside an OBS scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sourceName": {"type": "string", "description": "Name of the source in the scene."},
                "visible": {"type": "boolean", "description": "True to show, False to hide."},
                "sceneName": {
                    "type": "string",
                    "description": "Scene name. Omit to use the currently active Program scene.",
                },
            },
            "required": ["sourceName", "visible"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_refresh_browser_source",
        "description": "Force-refresh an OBS Browser Source (clears cache and reloads HTML/CSS/JS).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "inputName": {"type": "string", "description": "Exact name of the Browser Source."}
            },
            "required": ["inputName"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_get_screenshot",
        "description": (
            "Capture a live visual screenshot of an OBS scene or source and return it as an image "
            "for visual inspection."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sourceName": {
                    "type": "string",
                    "description": "Scene or source name to capture. Omit to capture the active Program scene.",
                },
                "width": {
                    "type": "integer",
                    "description": "Output image width in pixels (default 1280).",
                    "default": 1280,
                },
                "height": {
                    "type": "integer",
                    "description": "Output image height in pixels (default 720).",
                    "default": 720,
                },
                "imageFormat": {
                    "type": "string",
                    "enum": ["png", "jpg"],
                    "description": "Image format (default png).",
                    "default": "png",
                },
                "savePath": {
                    "type": "string",
                    "description": "Optional file path (e.g. /tmp/obs.png) to also save the screenshot.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_call_request",
        "description": "Low-level escape hatch: invoke any OBS WebSocket v5 requestType with JSON requestData.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "requestType": {"type": "string", "description": "OBS WebSocket v5 requestType."},
                "requestData": {
                    "type": "object",
                    "description": "Optional requestData object.",
                },
            },
            "required": ["requestType"],
            "additionalProperties": False,
        },
    },
]


def _text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


async def _resolve_scene_name(client: ObsWebSocketClient, scene_name: str | None) -> str:
    if scene_name:
        return scene_name
    resp = await client.call("GetCurrentProgramScene")
    return str(resp.get("currentProgramSceneName") or resp.get("sceneName") or "")


async def execute_tool(
    client: ObsWebSocketClient, name: str, arguments: dict[str, Any] | None
) -> dict[str, Any]:
    """Dispatch an MCP tool call to OBS WebSocket."""
    args = arguments or {}
    try:
        if name == "obs_get_status":
            version = await client.call("GetVersion")
            scene = await client.call("GetCurrentProgramScene")
            stream = await client.call("GetStreamStatus")
            record = await client.call("GetRecordStatus")
            result = {
                "obsVersion": version.get("obsVersion"),
                "obsWebSocketVersion": version.get("obsWebSocketVersion"),
                "platform": version.get("platform"),
                "currentScene": scene.get("currentProgramSceneName") or scene.get("sceneName"),
                "streaming": bool(stream.get("outputActive")),
                "recording": bool(record.get("outputActive")),
            }
            return _text_result(json.dumps(result, ensure_ascii=False, indent=2))

        if name == "obs_list_scenes":
            resp = await client.call("GetSceneList")
            scenes = [s.get("sceneName") for s in reversed(resp.get("scenes", []))]
            result = {
                "currentProgramSceneName": resp.get("currentProgramSceneName"),
                "currentPreviewSceneName": resp.get("currentPreviewSceneName"),
                "scenes": scenes,
            }
            return _text_result(json.dumps(result, ensure_ascii=False, indent=2))

        if name == "obs_set_scene":
            scene_name = str(args["sceneName"])
            await client.call("SetCurrentProgramScene", {"sceneName": scene_name})
            return _text_result(f"Switched active OBS scene to: {scene_name}")

        if name == "obs_list_scene_items":
            scene_name = await _resolve_scene_name(client, args.get("sceneName"))
            resp = await client.call("GetSceneItemList", {"sceneName": scene_name})
            items = []
            for item in reversed(resp.get("sceneItems", [])):
                transform = item.get("sceneItemTransform") or {}
                items.append(
                    {
                        "sceneItemId": item.get("sceneItemId"),
                        "sourceName": item.get("sourceName"),
                        "inputKind": item.get("inputKind"),
                        "enabled": bool(item.get("sceneItemEnabled")),
                        "x": transform.get("positionX"),
                        "y": transform.get("positionY"),
                        "width": transform.get("width"),
                        "height": transform.get("height"),
                    }
                )
            return _text_result(
                json.dumps({"sceneName": scene_name, "items": items}, ensure_ascii=False, indent=2)
            )

        if name == "obs_set_source_visible":
            scene_name = await _resolve_scene_name(client, args.get("sceneName"))
            source_name = str(args["sourceName"])
            visible = bool(args["visible"])
            item_resp = await client.call(
                "GetSceneItemId", {"sceneName": scene_name, "sourceName": source_name}
            )
            scene_item_id = item_resp["sceneItemId"]
            await client.call(
                "SetSceneItemEnabled",
                {
                    "sceneName": scene_name,
                    "sceneItemId": scene_item_id,
                    "sceneItemEnabled": visible,
                },
            )
            state_str = "visible" if visible else "hidden"
            return _text_result(f"Set '{source_name}' in '{scene_name}' to {state_str}.")

        if name == "obs_refresh_browser_source":
            input_name = str(args["inputName"])
            await client.call(
                "PressInputPropertiesButton",
                {"inputName": input_name, "propertyName": "refreshnocache"},
            )
            return _text_result(f"Refreshed browser source '{input_name}'.")

        if name == "obs_get_screenshot":
            source_name = await _resolve_scene_name(client, args.get("sourceName"))
            width = int(args.get("width") or 1280)
            height = int(args.get("height") or 720)
            image_format = str(args.get("imageFormat") or "png").lower()
            if image_format not in ("png", "jpg"):
                image_format = "png"

            resp = await client.call(
                "GetSourceScreenshot",
                {
                    "sourceName": source_name,
                    "imageFormat": image_format,
                    "imageWidth": width,
                    "imageHeight": height,
                },
            )
            raw_data = str(resp.get("imageData") or "")
            b64_data = raw_data.split(",", 1)[1] if "," in raw_data else raw_data
            if not b64_data:
                return _text_result(f"OBS returned empty screenshot data for '{source_name}'.", is_error=True)

            save_path = args.get("savePath")
            saved_note = ""
            if save_path:
                target = Path(str(save_path))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(base64.b64decode(b64_data))
                saved_note = f" (saved to {target})"

            mime = "image/jpeg" if image_format == "jpg" else "image/png"
            return {
                "content": [
                    {"type": "image", "data": b64_data, "mimeType": mime},
                    {
                        "type": "text",
                        "text": f"Captured {width}x{height} {image_format.upper()} screenshot of '{source_name}'{saved_note}.",
                    },
                ],
                "isError": False,
            }

        if name == "obs_call_request":
            req_type = str(args["requestType"])
            req_data = args.get("requestData")
            if req_data is not None and not isinstance(req_data, dict):
                return _text_result("requestData must be a JSON object.", is_error=True)
            resp = await client.call(req_type, req_data or {})
            return _text_result(json.dumps(resp, ensure_ascii=False, indent=2))

        return _text_result(f"Unknown tool: {name}", is_error=True)
    except KeyError as exc:
        return _text_result(f"Missing required argument: {exc}", is_error=True)
    except ObsWebSocketError as exc:
        return _text_result(str(exc), is_error=True)
    except Exception as exc:
        return _text_result(f"Tool '{name}' failed: {exc}", is_error=True)


async def handle_jsonrpc_message(
    msg: dict[str, Any], client: ObsWebSocketClient
) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and expect no response
    if msg_id is None:
        return None

    if method == "initialize":
        requested_version = params.get("protocolVersion")
        protocol_version = (
            requested_version
            if requested_version in SUPPORTED_PROTOCOL_VERSIONS
            else SUPPORTED_PROTOCOL_VERSIONS[0]
        )
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments")
        result = await execute_tool(client, tool_name, tool_args)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def run_stdio_server() -> None:
    """Main stdio loop reading newline-delimited JSON-RPC 2.0 messages."""
    client = ObsWebSocketClient()
    loop = asyncio.get_running_loop()

    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        if not isinstance(msg, dict):
            continue

        resp = await handle_jsonrpc_message(msg, client)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(run_stdio_server())
