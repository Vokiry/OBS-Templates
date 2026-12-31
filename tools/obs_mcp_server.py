#!/usr/bin/env python3
"""Lightweight MCP server (stdio JSON-RPC 2.0) for OBS Studio WebSocket v5.

Allows an AI agent to inspect OBS Studio scenes/sources, toggle visibility,
switch scenes, refresh Browser Sources, and capture live screenshots of any
scene or source via OBS's built-in WebSocket server (OBS 28+).

Environment variables:
    OBS_WS_HOST              WebSocket host (default: 127.0.0.1)
    OBS_WS_PORT              WebSocket port (default: 4455)
    OBS_WS_PASSWORD          WebSocket password (default: empty / no auth)
    OBS_MCP_SAVE_DIR         Allowed directory for screenshot savePath
                             (default: <tempdir>/obs-mcp-screenshots)
    OBS_MCP_ALLOW_RAW_REQUESTS
                             Set to "1" to allow mutating/arbitrary requests via obs_call_request
"""

import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosedError

SERVER_NAME = "obs-studio"
SERVER_VERSION = "1.1.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

OBS_OP_HELLO = 0
OBS_OP_IDENTIFY = 1
OBS_OP_IDENTIFIED = 2
OBS_OP_REQUEST = 6
OBS_OP_REQUEST_RESPONSE = 7

# Read-only safe OBS WebSocket v5 request prefixes/names allowed without opt-in
SAFE_RAW_REQUEST_EXACT = frozenset(
    {
        "GetVersion",
        "GetStats",
        "GetHotkeyList",
        "GetSceneList",
        "GetCurrentProgramScene",
        "GetCurrentPreviewScene",
        "GetSceneItemList",
        "GetSceneItemId",
        "GetSceneItemTransform",
        "GetSceneItemEnabled",
        "GetInputList",
        "GetInputSettings",
        "GetInputDefaultSettings",
        "GetInputPropertiesListPropertyItems",
        "GetInputMute",
        "GetInputVolume",
        "GetInputAudioMonitorType",
        "GetStreamStatus",
        "GetRecordStatus",
        "GetVirtualCamStatus",
        "GetSceneTransitionList",
        "GetCurrentSceneTransition",
        "GetVideoSettings",
        "GetProfileList",
        "GetSceneCollectionList",
        "GetGroupList",
        "GetGroupSceneItemList",
    }
)


def compute_obs_auth(password: str, salt: str, challenge: str) -> str:
    """Compute OBS WebSocket v5 SHA-256 authentication response."""
    secret_hash = hashlib.sha256((password + salt).encode("utf-8")).digest()
    secret = base64.b64encode(secret_hash).decode("ascii")
    auth_hash = hashlib.sha256((secret + challenge).encode("utf-8")).digest()
    return base64.b64encode(auth_hash).decode("ascii")


def _get_allowed_save_dir() -> Path:
    custom = os.environ.get("OBS_MCP_SAVE_DIR", "").strip()
    if custom:
        return Path(custom).expanduser().resolve()
    return (Path(tempfile.gettempdir()) / "obs-mcp-screenshots").resolve()


def _resolve_safe_save_path(raw_path: str) -> Path:
    allowed_dir = _get_allowed_save_dir()
    candidate = Path(str(raw_path)).expanduser()
    if not candidate.is_absolute():
        candidate = allowed_dir / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(allowed_dir)
    except ValueError as exc:
        raise ValueError(
            f"savePath must be inside allowed directory {allowed_dir} (override via OBS_MCP_SAVE_DIR)"
        ) from exc
    if resolved.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise ValueError("savePath must end with .png, .jpg, or .jpeg")
    return resolved


class ObsWebSocketError(RuntimeError):
    """Raised when OBS WebSocket returns an error or cannot connect."""


class ObsWebSocketClient:
    """Minimal async OBS WebSocket v5 client with lazy persistent connection reuse."""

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
        self._ws: Any = None
        self._lock = asyncio.Lock()

    @property
    def url(self) -> str:
        clean_host = self.host.strip()
        if ":" in clean_host and not clean_host.startswith("["):
            clean_host = f"[{clean_host}]"
        return f"ws://{clean_host}:{self.port}"

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def _ensure_connected(self) -> Any:
        if self._ws is not None:
            state = getattr(self._ws, "state", None)
            closed = getattr(self._ws, "closed", False)
            if not closed and (state is None or getattr(state, "name", "") == "OPEN"):
                return self._ws
            await self.close()

        ws = await websockets.connect(
            self.url,
            max_size=32 * 1024 * 1024,  # allow 1080p PNG screenshots
            open_timeout=5.0,
        )
        try:
            await self._handshake(ws)
        except Exception:
            try:
                await ws.close()
            except Exception:
                pass
            raise
        self._ws = ws
        return ws

    async def call(self, request_type: str, request_data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute an OBS WebSocket v5 request (reusing persistent connection with 1 reconnect)."""
        async with self._lock:
            for attempt in range(2):
                try:
                    async with asyncio.timeout(self.timeout):
                        ws = await self._ensure_connected()
                        return await self._send_request(ws, request_type, request_data or {})
                except ObsWebSocketError:
                    raise
                except ConnectionClosedError as exc:
                    await self.close()
                    if exc.rcvd is not None and exc.rcvd.code == 4009:
                        raise ObsWebSocketError(
                            "OBS WebSocket authentication failed (close code 4009). Check OBS_WS_PASSWORD."
                        ) from exc
                    if attempt == 0:
                        continue
                    raise ObsWebSocketError(f"OBS WebSocket connection closed: {exc}") from exc
                except TimeoutError as exc:
                    await self.close()
                    raise ObsWebSocketError(
                        f"Timed out talking to OBS WebSocket at {self.url}. Is OBS Studio running?"
                    ) from exc
                except OSError as exc:
                    await self.close()
                    raise ObsWebSocketError(
                        f"Could not connect to OBS WebSocket at {self.url} ({exc}). "
                        "Make sure OBS Studio is running and Tools -> WebSocket Server Settings is enabled."
                    ) from exc
                except Exception as exc:
                    await self.close()
                    raise ObsWebSocketError(f"OBS WebSocket error: {exc}") from exc
        raise ObsWebSocketError("OBS WebSocket call failed after reconnect attempt")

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
        try:
            raw_ident = await ws.recv()
        except ConnectionClosedError as exc:
            if exc.rcvd is not None and exc.rcvd.code == 4009:
                raise ObsWebSocketError(
                    "OBS WebSocket authentication failed (close code 4009). Check OBS_WS_PASSWORD."
                ) from exc
            raise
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
        "description": "List all scenes in the active OBS Studio scene collection.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "obs_set_scene",
        "description": "Switch the active OBS Studio program scene.",
        "inputSchema": {
            "type": "object",
            "properties": {"sceneName": {"type": "string", "description": "Exact name of the scene."}},
            "required": ["sceneName"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_list_scene_items",
        "description": "List all sources/items inside a scene (defaults to the active program scene).",
        "inputSchema": {
            "type": "object",
            "properties": {"sceneName": {"type": "string", "description": "Optional scene name."}},
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_set_source_visible",
        "description": "Show or hide a source/item inside an OBS scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sceneName": {"type": "string", "description": "Optional scene name (defaults to active scene)."},
                "sourceName": {"type": "string", "description": "Exact source name in the scene."},
                "visible": {"type": "boolean", "description": "True to show, False to hide."},
            },
            "required": ["sourceName", "visible"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_refresh_browser_source",
        "description": "Force a Browser Source to refresh without cache.",
        "inputSchema": {
            "type": "object",
            "properties": {"inputName": {"type": "string", "description": "Exact Browser Source name."}},
            "required": ["inputName"],
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_get_screenshot",
        "description": "Capture a screenshot of an OBS scene or source (defaults to active program scene).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sourceName": {"type": "string", "description": "Optional scene or source name."},
                "width": {"type": "integer", "description": "Target image width (8..4096, default 1280)."},
                "height": {"type": "integer", "description": "Optional target height (8..4096). Omit to keep aspect ratio."},
                "imageFormat": {"type": "string", "enum": ["png", "jpg"], "description": "Image format."},
                "savePath": {"type": "string", "description": "Optional path inside OBS_MCP_SAVE_DIR."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "obs_call_request",
        "description": (
            "Call an OBS WebSocket v5 request. By default only safe read-only Get* requests are allowed; "
            "set OBS_MCP_ALLOW_RAW_REQUESTS=1 to enable mutating RPCs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "requestType": {"type": "string", "description": "OBS WebSocket v5 requestType."},
                "requestData": {"type": "object", "description": "Optional JSON requestData."},
            },
            "required": ["requestType"],
            "additionalProperties": False,
        },
    },
]


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


async def _resolve_scene_name(client: ObsWebSocketClient, scene_name: str | None) -> str:
    if scene_name:
        return str(scene_name)
    resp = await client.call("GetCurrentProgramScene")
    current = resp.get("currentProgramSceneName")
    if not current:
        raise ObsWebSocketError("OBS did not return an active program scene name.")
    return str(current)


def _validate_dimension(raw: Any, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{label} must be an integer between 8 and 4096")
    return max(8, min(4096, raw))


async def execute_tool(
    client: ObsWebSocketClient, name: str, arguments: dict[str, Any] | None
) -> dict[str, Any]:
    """Dispatch a single MCP tool call to the OBS WebSocket v5 client."""
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == "obs_get_status":
            version = await client.call("GetVersion")
            scene = await client.call("GetCurrentProgramScene")
            stream = await client.call("GetStreamStatus")
            record = await client.call("GetRecordStatus")
            result = {
                "obsVersion": version.get("obsVersion"),
                "obsWebSocketVersion": version.get("obsWebSocketVersion"),
                "currentScene": scene.get("currentProgramSceneName"),
                "streamActive": bool(stream.get("outputActive")),
                "recordActive": bool(record.get("outputActive")),
                "recordPaused": bool(record.get("outputPaused")),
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
            visible_raw = args["visible"]
            if not isinstance(visible_raw, bool):
                return _text_result("'visible' must be a boolean.", is_error=True)
            item_resp = await client.call(
                "GetSceneItemId", {"sceneName": scene_name, "sourceName": source_name}
            )
            scene_item_id = item_resp["sceneItemId"]
            await client.call(
                "SetSceneItemEnabled",
                {
                    "sceneName": scene_name,
                    "sceneItemId": scene_item_id,
                    "sceneItemEnabled": visible_raw,
                },
            )
            state_str = "visible" if visible_raw else "hidden"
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
            width = _validate_dimension(args["width"], "width") if args.get("width") is not None else 1280
            height = _validate_dimension(args["height"], "height") if args.get("height") is not None else None
            image_format = str(args.get("imageFormat") or "png").lower()
            if image_format not in ("png", "jpg"):
                image_format = "png"

            req_data: dict[str, Any] = {
                "sourceName": source_name,
                "imageFormat": image_format,
                "imageWidth": width,
            }
            if height is not None:
                req_data["imageHeight"] = height

            resp = await client.call("GetSourceScreenshot", req_data)
            raw_data = str(resp.get("imageData") or "")
            b64_data = raw_data.split(",", 1)[1] if "," in raw_data else raw_data
            if not b64_data:
                return _text_result(f"OBS returned empty screenshot data for '{source_name}'.", is_error=True)

            save_path = args.get("savePath")
            saved_note = ""
            if save_path:
                target = _resolve_safe_save_path(str(save_path))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(base64.b64decode(b64_data))
                saved_note = f" (saved to {target})"

            mime = "image/jpeg" if image_format == "jpg" else "image/png"
            dims = f"{width}x{height}" if height is not None else f"{width}px wide"
            return {
                "content": [
                    {"type": "image", "data": b64_data, "mimeType": mime},
                    {
                        "type": "text",
                        "text": f"Captured {dims} {image_format.upper()} screenshot of '{source_name}'{saved_note}.",
                    },
                ],
                "isError": False,
            }

        if name == "obs_call_request":
            req_type = str(args["requestType"])
            allow_raw = os.environ.get("OBS_MCP_ALLOW_RAW_REQUESTS", "").strip() == "1"
            if not allow_raw and req_type not in SAFE_RAW_REQUEST_EXACT:
                return _text_result(
                    f"Request '{req_type}' is blocked by default safety policy. "
                    "Set OBS_MCP_ALLOW_RAW_REQUESTS=1 to allow mutating/arbitrary OBS RPCs.",
                    is_error=True,
                )
            req_data = args.get("requestData")
            if req_data is not None and not isinstance(req_data, dict):
                return _text_result("requestData must be a JSON object.", is_error=True)
            resp = await client.call(req_type, req_data or {})
            return _text_result(json.dumps(resp, ensure_ascii=False, indent=2))

        return _text_result(f"Unknown tool: {name}", is_error=True)
    except KeyError as exc:
        return _text_result(f"Missing required argument: {exc}", is_error=True)
    except ValueError as exc:
        return _text_result(str(exc), is_error=True)
    except ObsWebSocketError as exc:
        return _text_result(str(exc), is_error=True)
    except Exception as exc:
        return _text_result(f"Tool '{name}' failed: {exc}", is_error=True)


async def handle_jsonrpc_message(
    msg: dict[str, Any], client: ObsWebSocketClient
) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
        }

    # Notifications omit the 'id' key entirely and expect no response
    if "id" not in msg:
        return None

    msg_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32602, "message": "Invalid params: expected JSON object"},
        }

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

    try:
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

            try:
                resp = await handle_jsonrpc_message(msg, client)
            except Exception as exc:
                msg_id = msg.get("id") if isinstance(msg, dict) else None
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32603, "message": f"Internal error: {exc}"},
                }

            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(run_stdio_server())
