"""Zero-dependency stdio MCP (Model Context Protocol) server for agb (Agent Bridge)."""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .actions import (
    close_app,
    get_app_logs,
    get_device_state,
    get_keep_awake_status,
    get_notifications,
    hide_keyboard,
    list_apps,
    longpress,
    open_target,
    press_key,
    run_doctor,
    scroll_until,
    set_keep_awake,
    swipe,
    tap,
    type_text,
    wait_for_element,
)
from .adb import AdbClient, AdbError
from .annotate import save_screenshot
from .headless import headless_status, list_displays, show_headless, start_headless, stop_headless
from .ocr import inspect_screen
from .popup import dismiss_popups
from .ui import capture_snapshot, find_elements, load_snapshot
from .wifi import wifi_connect, wifi_disconnect, wifi_enable, wifi_pair, wifi_status

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "agb_state",
        "description": "Get compact Android device state (foreground app, screen size, display/wake, battery, keyboard) or list connected devices.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "serial": {"type": "string", "description": "Optional device serial (USB or IP:PORT)"},
                "list_devices": {"type": "boolean", "description": "If true, list all connected devices instead of state"},
            },
        },
    },
    {
        "name": "agb_inspect",
        "description": "Smart screen inspection: fast semantic UI tree with @eN refs -> warm indra-ocr for opaque WebViews/browsers (or when ocr=true) -> gridded screenshot fallback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "serial": {"type": "string"},
                "ocr": {"type": "boolean", "description": "Force indra-ocr even on native screens"},
                "interactive": {"type": "boolean", "description": "Only interactive elements (UI tree mode)"},
                "tail": {"type": "boolean", "description": "Keep last max elements (ideal for chats/logs)"},
                "all": {"type": "boolean", "description": "Include status bar, soft keyboard, and layout containers"},
                "max": {"type": "integer", "description": "Max elements to return (default 150)"},
                "min_conf": {"type": "number", "description": "Minimum OCR confidence 0-1 (default 0.55)"},
            },
        },
    },
    {
        "name": "agb_find",
        "description": "Search UI elements by text, id:<res>, desc:<str>, role:<r>, or class:<c>.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Element search query"},
                "cached": {"type": "boolean", "description": "Search cached snapshot without re-dumping"},
                "serial": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "agb_tap",
        "description": "Tap or long-press a UI target (@eN ref, text, id:<res>, or x,y pixel coordinates).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Target (@e3, 'Settings', id:cart_btn, or 360,800)"},
                "longpress_ms": {"type": "integer", "description": "If >0, long-press for this duration in ms"},
                "fresh": {"type": "boolean", "description": "Force fresh UI dump before resolving"},
                "index": {"type": "integer", "description": "Match index if multiple elements match (default 0)"},
                "serial": {"type": "string"},
            },
            "required": ["target"],
        },
    },
    {
        "name": "agb_type",
        "description": "Type text into the focused input or a target element, with optional clear, Enter, and keyboard hide.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type"},
                "target": {"type": "string", "description": "Optional target (@eN, text, id:..., x,y) to tap first"},
                "clear": {"type": "boolean", "description": "Clear existing text before typing"},
                "enter": {"type": "boolean", "description": "Press Enter after typing"},
                "hide_keyboard": {"type": "boolean", "description": "Dismiss soft keyboard after typing"},
                "fresh": {"type": "boolean"},
                "serial": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "agb_scroll",
        "description": "Scroll viewport (down|up|left|right), swipe raw coordinates (x1,y1,x2,y2), or scroll until an element query appears.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "left", "right"], "description": "Viewport scroll direction (default down)"},
                "spec": {"type": "string", "description": "Raw finger swipe spec (up|down|left|right or x1,y1,x2,y2); overrides direction"},
                "until_query": {"type": "string", "description": "If set, scroll repeatedly until an element matching this query appears"},
                "max_scrolls": {"type": "integer", "description": "Max scrolls for until_query (default 10)"},
                "distance": {"type": "number", "description": "Screen fraction 0.1-0.9 (default 0.55)"},
                "ms": {"type": "integer", "description": "Swipe duration in ms (default 300)"},
                "serial": {"type": "string"},
            },
        },
    },
    {
        "name": "agb_key",
        "description": "Press a semantic Android key (back, home, recents, enter, wake, sleep, volup, voldown, etc.), numeric keycode, or hide_keyboard.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key name, numeric keycode, or 'hide_keyboard'"},
                "serial": {"type": "string"},
            },
            "required": ["key"],
        },
    },
    {
        "name": "agb_app",
        "description": "Open an app/URL (with optional startup popup dismissal), force-stop an app, or list installed packages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["open", "close", "list"], "description": "App action"},
                "target": {"type": "string", "description": "Package name, fuzzy app name, pkg/activity, or URL (for open/close)"},
                "dismiss": {"type": "boolean", "description": "After open, wait briefly and auto-dismiss startup popups"},
                "allow_permissions": {"type": "boolean", "description": "Accept OS permission dialogs when dismiss=true"},
                "third_party": {"type": "boolean", "description": "Only user-installed apps (for list)"},
                "filter": {"type": "string", "description": "Case-insensitive package filter (for list)"},
                "serial": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "agb_dismiss",
        "description": "Safely detect and dismiss promo banners, modals, dialogs, and (opt-in) OS runtime permission prompts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max": {"type": "integer", "description": "Max stacked popups to dismiss (default 3)"},
                "allow_permissions": {"type": "boolean", "description": "Also accept Android runtime permission prompts"},
                "dry_run": {"type": "boolean", "description": "Detect without tapping"},
                "serial": {"type": "string"},
            },
        },
    },
    {
        "name": "agb_wait",
        "description": "Wait until a UI element matching query appears (or disappears when gone=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Element query"},
                "timeout": {"type": "number", "description": "Timeout in seconds (default 10)"},
                "interval": {"type": "number", "description": "Poll interval in seconds (default 0.6)"},
                "gone": {"type": "boolean", "description": "Wait for element to disappear"},
                "serial": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "agb_screenshot",
        "description": "Capture a PNG screenshot with optional @eN Set-of-Mark boxes or device-pixel coordinate grid. Returns metadata and optional native image block.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "annotate": {"type": "boolean", "description": "Overlay @eN bounding boxes"},
                "grid": {"type": "boolean", "description": "Overlay real device-pixel coordinate grid"},
                "max_width": {"type": "integer", "description": "Resize width in px (default 540)"},
                "out": {"type": "string", "description": "Optional output file path"},
                "include_image": {"type": "boolean", "description": "Return PNG inline as native MCP image content (default true)"},
                "serial": {"type": "string"},
            },
        },
    },
    {
        "name": "agb_device",
        "description": "Wireless ADB management (status/enable/pair/connect/disconnect), health doctor, filtered app logcat, active notifications, or raw adb shell.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wifi_action": {"type": "string", "enum": ["status", "enable", "pair", "connect", "disconnect"]},
                "endpoint": {"type": "string", "description": "IP or IP:PORT (for wifi pair/connect/disconnect)"},
                "code": {"type": "string", "description": "6-digit pairing code (for wifi pair)"},
                "port": {"type": "integer", "description": "TCP port for wifi enable (default 5555)"},
                "doctor": {"type": "boolean", "description": "If true, run agb doctor health check"},
                "logs": {"type": "boolean", "description": "If true, fetch filtered logcat"},
                "logs_pkg": {"type": "string", "description": "Package filter for logs"},
                "logs_level": {"type": "string", "description": "Min logcat level V|D|I|W|E|F (default W)"},
                "logs_tail": {"type": "integer", "description": "Max log lines (default 40)"},
                "headless_action": {"type": "string", "enum": ["start", "show", "stop", "status", "displays"], "description": "Hidden virtual display control (apps run off main phone screen; 'show' previews live on PC via scrcpy)"},
                "headless_show": {"type": "boolean", "description": "If true on headless start, open a live scrcpy PC window for the virtual display"},
                "headless_keep_awake": {"type": "boolean", "description": "If true on headless start, keep device awake until headless stop"},
                "keep_awake": {"type": "string", "enum": ["on", "off", "status"], "description": "Toggle anti-sleep (svc power stayon true|false) or inspect status"},
                "headless_size": {"type": "string", "description": "Virtual display WxH for headless start (default 720x1544)"},
                "headless_dpi": {"type": "integer", "description": "Virtual display DPI for headless start (default 320)"},
                "notifications": {"type": "boolean", "description": "If true, list active Android notifications"},
                "shell_cmd": {"type": "string", "description": "Run a raw adb shell command"},
                "serial": {"type": "string"},
            },
        },
    },
]


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _json_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    return _text_result(json.dumps(payload, ensure_ascii=False, indent=2), is_error=is_error)


def _image_block(path: str | Path) -> dict[str, Any]:
    data = Path(path).read_bytes()
    return {
        "type": "image",
        "data": base64.b64encode(data).decode("ascii"),
        "mimeType": "image/png",
    }


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute one MCP tool call and return an MCP CallToolResult dict."""
    args = arguments or {}
    serial = args.get("serial") or None

    try:
        adb = AdbClient(serial=serial)

        if name == "agb_state":
            if args.get("list_devices"):
                devs = [d.to_dict() for d in adb.list_devices()]
                return _json_result({"devices": devs})
            return _json_result(get_device_state(adb))

        if name == "agb_inspect":
            res = inspect_screen(
                adb,
                force_ocr=bool(args.get("ocr", False)),
                interactive_only=bool(args.get("interactive", False)),
                include_all=bool(args.get("all", False)),
                max_elements=int(args.get("max", 150)),
                tail=bool(args.get("tail", False)),
                min_conf=float(args.get("min_conf", 0.55)),
            )
            mode = res["mode"]
            if mode in {"ui_tree", "indra_ocr"}:
                snap = res["snapshot"]
                header = f"# inspect mode={mode} serial={snap.serial} pkg={snap.package or '-'} elements={len(snap.elements)}"
                lines = [header, *(e.format_line() for e in snap.elements)]
                return _text_result("\n".join(lines))
            fb = res["fallback"]
            content: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"mode": mode, "ocr_error": res.get("ocr_error", ""), "fallback": fb},
                        ensure_ascii=False,
                    ),
                }
            ]
            if fb and Path(fb["path"]).is_file():
                content.append(_image_block(fb["path"]))
            return {"content": content, "isError": False}

        if name == "agb_find":
            query = str(args.get("query", "")).strip()
            if not query:
                return _text_result("Missing required parameter: query", is_error=True)
            snap = load_snapshot(adb.resolve_serial()) if args.get("cached") else None
            if snap is None:
                snap = capture_snapshot(adb, save=True)
            matches = find_elements(snap, query)
            return _json_result(
                {"query": query, "count": len(matches), "matches": [m.to_dict() for m in matches]}
            )

        if name == "agb_tap":
            target = str(args.get("target", "")).strip()
            if not target:
                return _text_result("Missing required parameter: target", is_error=True)
            lp_ms = int(args.get("longpress_ms", 0) or 0)
            fresh = bool(args.get("fresh", False))
            index = int(args.get("index", 0) or 0)
            if lp_ms > 0:
                res = longpress(adb, target, duration_ms=lp_ms, fresh=fresh, index=index)
            else:
                res = tap(adb, target, fresh=fresh, index=index)
            return _json_result(res)

        if name == "agb_type":
            text = str(args.get("text", ""))
            res = type_text(
                adb,
                text,
                target=args.get("target"),
                clear=bool(args.get("clear", False)),
                enter=bool(args.get("enter", False)),
                hide_kb=bool(args.get("hide_keyboard", False)),
                fresh=bool(args.get("fresh", False)),
            )
            return _json_result(res)

        if name == "agb_scroll":
            until_q = args.get("until_query")
            distance = float(args.get("distance", 0.55))
            ms = int(args.get("ms", 300))
            if until_q:
                res = scroll_until(
                    adb,
                    str(until_q),
                    direction=str(args.get("direction", "down")),
                    max_scrolls=int(args.get("max_scrolls", 10)),
                    distance=distance,
                    duration_ms=ms,
                )
                return _json_result(res)
            if args.get("spec"):
                res = swipe(adb, str(args["spec"]), duration_ms=ms, distance=distance, scroll_semantics=False)
                return _json_result(res)
            res = swipe(
                adb,
                str(args.get("direction", "down")),
                duration_ms=ms,
                distance=distance,
                scroll_semantics=True,
            )
            return _json_result(res)

        if name == "agb_key":
            k = str(args.get("key", "")).strip()
            if not k:
                return _text_result("Missing required parameter: key", is_error=True)
            if k.lower() in {"hide_keyboard", "hide-keyboard"}:
                return _json_result(hide_keyboard(adb))
            return _json_result(press_key(adb, k))

        if name == "agb_app":
            action = str(args.get("action", "")).lower()
            if action == "list":
                pkgs = list_apps(
                    adb,
                    third_party=bool(args.get("third_party", False)),
                    query=args.get("filter"),
                )
                return _json_result({"count": len(pkgs), "packages": pkgs})
            target = str(args.get("target", "")).strip()
            if not target:
                return _text_result(f"Missing required parameter 'target' for action={action}", is_error=True)
            if action == "open":
                res = open_target(adb, target)
                if args.get("dismiss"):
                    time.sleep(2.5)
                    res["dismiss"] = dismiss_popups(
                        adb, allow_permissions=bool(args.get("allow_permissions", False))
                    )
                return _json_result(res)
            if action == "close":
                return _json_result(close_app(adb, target))
            return _text_result(f"Unsupported app action: {action!r}", is_error=True)

        if name == "agb_dismiss":
            res = dismiss_popups(
                adb,
                max_attempts=int(args.get("max", 3)),
                allow_permissions=bool(args.get("allow_permissions", False)),
                dry_run=bool(args.get("dry_run", False)),
            )
            return _json_result(res)

        if name == "agb_wait":
            query = str(args.get("query", "")).strip()
            if not query:
                return _text_result("Missing required parameter: query", is_error=True)
            res = wait_for_element(
                adb,
                query,
                timeout=float(args.get("timeout", 10.0)),
                interval=float(args.get("interval", 0.6)),
                gone=bool(args.get("gone", False)),
            )
            return _json_result(res)

        if name == "agb_screenshot":
            annotate = bool(args.get("annotate", False))
            grid = bool(args.get("grid", False))
            max_width = int(args.get("max_width", 540))
            include_image = bool(args.get("include_image", True))
            snap = capture_snapshot(adb, save=True) if annotate else None
            info = save_screenshot(
                adb,
                out_path=args.get("out"),
                annotate_snapshot=snap,
                max_width=max_width,
                grid=grid,
            )
            content = [{"type": "text", "text": json.dumps(info, ensure_ascii=False)}]
            if include_image and Path(info["path"]).is_file():
                content.append(_image_block(info["path"]))
            return {"content": content, "isError": False}

        if name == "agb_device":
            if args.get("keep_awake"):
                ka = str(args["keep_awake"]).lower()
                if ka == "status":
                    return _json_result(get_keep_awake_status(adb))
                return _json_result(set_keep_awake(adb, enabled=(ka == "on")))
            if args.get("headless_action"):
                hact = str(args["headless_action"]).lower()
                if hact == "start":
                    return _json_result(
                        start_headless(
                            adb,
                            size=str(args.get("headless_size", "720x1544")),
                            dpi=int(args.get("headless_dpi", 320)),
                            show=bool(args.get("headless_show", False)),
                            keep_awake=bool(args.get("headless_keep_awake", False)),
                        )
                    )
                if hact in {"show", "preview", "watch"}:
                    return _json_result(
                        show_headless(
                            adb,
                            size=str(args.get("headless_size", "720x1544")),
                            dpi=int(args.get("headless_dpi", 320)),
                        )
                    )
                if hact == "stop":
                    return _json_result(stop_headless(adb))
                if hact == "displays":
                    return _json_result({"displays": list_displays(adb)})
                return _json_result(headless_status(adb))
            if args.get("doctor"):
                return _json_result(run_doctor(serial=serial))
            if args.get("logs") or args.get("logs_pkg"):
                res = get_app_logs(
                    adb,
                    package=args.get("logs_pkg"),
                    tail=int(args.get("logs_tail", 40)),
                    level=str(args.get("logs_level", "W")),
                )
                return _json_result(res)
            if args.get("wifi_action"):
                wact = str(args["wifi_action"]).lower()
                if wact == "status":
                    return _json_result(wifi_status(adb))
                if wact == "enable":
                    return _json_result(wifi_enable(adb, port=int(args.get("port", 5555))))
                if wact == "pair":
                    return _json_result(
                        wifi_pair(adb, str(args.get("endpoint", "")), str(args.get("code", "")))
                    )
                if wact == "connect":
                    return _json_result(wifi_connect(adb, target=args.get("endpoint")))
                if wact == "disconnect":
                    return _json_result(wifi_disconnect(adb, target=args.get("endpoint")))
                return _text_result(f"Unsupported wifi_action: {wact!r}", is_error=True)
            if args.get("notifications"):
                notifs = get_notifications(adb)
                return _json_result({"count": len(notifs), "notifications": notifs})
            if args.get("shell_cmd"):
                out = adb.shell(str(args["shell_cmd"]), check=False)
                return _text_result(out)
            return _text_result(
                "Specify one of: wifi_action, notifications=true, or shell_cmd.", is_error=True
            )

        return _text_result(f"Unknown tool: {name}", is_error=True)

    except AdbError as exc:
        return _text_result(str(exc), is_error=True)
    except Exception as exc:
        return _text_result(f"Internal error in {name}: {exc}", is_error=True)


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and expect no reply
    if msg_id is None:
        return None

    if method == "initialize":
        req_ver = params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": str(req_ver),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agb", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        result = call_tool(tool_name, tool_args)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Run the newline-delimited JSON-RPC 2.0 MCP loop on stdin/stdout."""
    inp = stdin or sys.stdin
    out = stdout or sys.stdout

    for raw_line in inp:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            out.write(json.dumps(err, ensure_ascii=False) + "\n")
            out.flush()
            continue

        if not isinstance(msg, dict):
            continue

        resp = handle_message(msg)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()
    return 0
