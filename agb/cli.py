"""Command-line interface for agb (Agent Bridge)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from typing import Any, Sequence

from . import __version__
from .actions import (
    clipboard_op,
    close_app,
    get_app_logs,
    get_current_activity,
    get_device_state,
    get_keep_awake_status,
    get_notifications,
    hide_keyboard,
    list_apps,
    longpress,
    open_target,
    press_key,
    run_doctor,
    run_script,
    scroll_until,
    set_keep_awake,
    swipe,
    tap,
    type_text,
    wait_for_element,
)
from .adb import AdbClient, AdbError
from .annotate import save_screenshot
from .fast import daemon_status, start_daemon, stop_daemon
from .headless import headless_status, list_displays, show_headless, start_headless, stop_headless
from .mcp_server import serve_stdio
from .ocr import inspect_screen, ping_ocr_server, stop_ocr_server
from .popup import dismiss_popups
from .ui import capture_snapshot, find_elements, load_latest_snapshot, load_snapshot
from .wifi import wifi_connect, wifi_disconnect, wifi_enable, wifi_pair, wifi_status


def _emit(payload: Any, *, as_json: bool, text: str | None = None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif text is not None:
        print(text)


def _extract_global_flags(argv: Sequence[str]) -> tuple[str | None, bool, list[str]]:
    """Allow -s/--serial and --json anywhere before or after subcommands (except after `adb`/`shell`)."""
    serial: str | None = None
    as_json = False
    rest: list[str] = []
    i = 0
    passthrough = False
    while i < len(argv):
        tok = argv[i]
        if not passthrough and tok in {"adb", "shell"}:
            passthrough = True
            rest.append(tok)
            i += 1
            continue
        if not passthrough and tok == "--json":
            as_json = True
            i += 1
            continue
        if not passthrough and tok in {"-s", "--serial"}:
            if i + 1 >= len(argv):
                raise AdbError("Missing value for -s/--serial", exit_code=2)
            serial = argv[i + 1]
            i += 2
            continue
        if not passthrough and tok.startswith("--serial="):
            serial = tok.split("=", 1)[1]
            i += 1
            continue
        if not passthrough and tok in {"-d", "--display"}:
            if i + 1 >= len(argv):
                raise AdbError("Missing value for -d/--display", exit_code=2)
            os.environ["AGB_DISPLAY"] = argv[i + 1]
            i += 2
            continue
        if not passthrough and tok.startswith("--display="):
            os.environ["AGB_DISPLAY"] = tok.split("=", 1)[1]
            i += 1
            continue
        rest.append(tok)
        i += 1
    return serial, as_json, rest


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agb",
        description="agb (Agent Bridge) — adb-like CLI for AI agents to inspect and control Android apps.",
    )
    p.add_argument("-s", "--serial", help="Target device serial (or set AGB_SERIAL)")
    p.add_argument("-d", "--display", type=int, help="Target display ID (e.g. hidden virtual display ID)")
    p.add_argument("--json", action="store_true", help="Emit structured JSON output")
    p.add_argument("-V", "--version", action="version", version=f"agb {__version__}")

    sub = p.add_subparsers(dest="command", metavar="<command>")

    # Observation
    sub.add_parser("devices", help="List connected Android devices")
    sub.add_parser("state", help="Show compact device state (foreground app, screen, battery, keyboard)")
    sub.add_parser("current", help="Show current foreground package/activity")

    p_snap = sub.add_parser("snapshot", aliases=["snap"], help="Capture semantic UI tree with @e1/@e2 refs")
    p_snap.add_argument("-i", "--interactive", action="store_true", help="Only interactive elements")
    p_snap.add_argument("-a", "--all", action="store_true", help="Include layout containers, status bar, and keyboard")
    p_snap.add_argument("--max", type=int, default=200, help="Max elements to return (default 200)")
    p_snap.add_argument("--tail", action="store_true", help="Keep the last --max elements (ideal for chats/logs)")
    p_snap.add_argument("--compressed", action="store_true", help="Use compressed UI hierarchy")

    p_inspect = sub.add_parser(
        "inspect",
        aliases=["ocr", "see"],
        help="Smart screen inspection: UI tree -> indra-ocr (default visual) -> gridded screenshot fallback",
    )
    p_inspect.add_argument("--ocr", action="store_true", help="Force indra-ocr even when UI tree is available")
    p_inspect.add_argument("-i", "--interactive", action="store_true", help="Only interactive elements (UI tree mode)")
    p_inspect.add_argument("-a", "--all", action="store_true", help="Include status bar / layout containers")
    p_inspect.add_argument("--max", type=int, default=200, help="Max elements to return (default 200)")
    p_inspect.add_argument("--tail", action="store_true", help="Keep last --max elements (UI tree mode)")
    p_inspect.add_argument("--min-conf", type=float, default=0.55, help="Min indra-ocr confidence 0-1 (default 0.55)")

    p_find = sub.add_parser("find", help="Search UI elements by text, id:<res>, desc:<str>, role:<r>, class:<c>")
    p_find.add_argument("query", help="Search query")
    p_find.add_argument("--cached", action="store_true", help="Search last cached snapshot without re-dumping")

    p_shot = sub.add_parser("screenshot", aliases=["shot"], help="Capture PNG screenshot (optional @eN boxes or coordinate grid)")
    p_shot.add_argument("-o", "--out", help="Output PNG path (default: temp file)")
    p_shot.add_argument("--annotate", action="store_true", help="Overlay @eN Set-of-Mark bounding boxes")
    p_shot.add_argument("--grid", action="store_true", help="Overlay real device-pixel coordinate grid (for WebViews/vision)")
    p_shot.add_argument("--grid-step", type=int, default=120, help="Grid spacing in device pixels (default 120)")
    p_shot.add_argument("--all", action="store_true", help="Annotate non-interactive elements too")
    p_shot.add_argument("--max-width", type=int, default=0, help="Resize width (e.g. 720 or 1080) for vision models")

    p_notif = sub.add_parser("notifications", aliases=["notifs"], help="List active notifications")
    p_notif.add_argument("--limit", type=int, default=25, help="Max notifications to show")

    p_clip = sub.add_parser("clipboard", aliases=["clip"], help="Get or set device clipboard")
    p_clip.add_argument("text", nargs="?", help="Text to set (omit to read clipboard)")

    p_logs = sub.add_parser("logs", aliases=["logcat"], help="Show filtered Android logcat output (by app/level)")
    p_logs.add_argument("--pkg", help="Filter logs to a specific app package (resolves PID)")
    p_logs.add_argument("--tail", type=int, default=40, help="Last N log lines (default 40)")
    p_logs.add_argument("--level", default="W", help="Min log level: V|D|I|W|E|F (default W)")
    p_logs.add_argument("--grep", help="Case-insensitive substring filter")
    p_logs.add_argument("--clear", action="store_true", help="Clear device logcat ring buffer")

    sub.add_parser("doctor", help="Check health of adb, device, fast RPC daemon, indra-ocr, and Pillow")

    # Interaction
    p_tap = sub.add_parser("tap", help="Tap @eN ref, text, id:<res>, or x,y coordinates")
    p_tap.add_argument("target", help="Target (@e3, 'Settings', id:search, or 360,800)")
    p_tap.add_argument("--fresh", action="store_true", help="Force fresh UI dump before resolving")
    p_tap.add_argument("--index", type=int, default=0, help="Match index if multiple elements match")

    p_lp = sub.add_parser("longpress", help="Long-press @eN ref, text, id:<res>, or x,y")
    p_lp.add_argument("target", help="Target element or x,y")
    p_lp.add_argument("--ms", type=int, default=800, help="Hold duration in ms (default 800)")
    p_lp.add_argument("--fresh", action="store_true", help="Force fresh UI dump")
    p_lp.add_argument("--index", type=int, default=0, help="Match index")

    p_type = sub.add_parser("type", help="Type text into focused input or specified target")
    p_type.add_argument("text", help="Text to type")
    p_type.add_argument("-t", "--target", help="Tap this target (@eN, text, id:..., x,y) before typing")
    p_type.add_argument("--clear", action="store_true", help="Clear existing text before typing")
    p_type.add_argument("--enter", action="store_true", help="Press Enter after typing")
    p_type.add_argument("--hide-keyboard", action="store_true", help="Dismiss soft keyboard after typing")
    p_type.add_argument("--fresh", action="store_true", help="Force fresh UI dump for --target")

    sub.add_parser("hide-keyboard", help="Dismiss soft keyboard if currently visible")

    p_swipe = sub.add_parser("swipe", help="Swipe finger (up|down|left|right or x1,y1,x2,y2)")
    p_swipe.add_argument("spec", help="Direction (up|down|left|right) or x1,y1,x2,y2")
    p_swipe.add_argument("--ms", type=int, default=300, help="Duration in ms (default 300)")
    p_swipe.add_argument("--distance", type=float, default=0.6, help="Screen fraction 0.1-0.9 (default 0.6)")

    p_scroll = sub.add_parser("scroll", help="Scroll viewport (down|up|left|right)")
    p_scroll.add_argument("direction", choices=["up", "down", "left", "right"], help="Viewport scroll direction")
    p_scroll.add_argument("--ms", type=int, default=350, help="Duration in ms (default 350)")
    p_scroll.add_argument("--distance", type=float, default=0.6, help="Screen fraction 0.1-0.9 (default 0.6)")

    p_su = sub.add_parser("scroll-until", help="Scroll until an element matching query appears")
    p_su.add_argument("query", help="Element query (text, id:..., desc:..., role:...)")
    p_su.add_argument("--dir", dest="direction", choices=["up", "down", "left", "right"], default="down", help="Scroll direction (default down)")
    p_su.add_argument("--max", type=int, default=10, help="Max scrolls before failing (default 10)")
    p_su.add_argument("--distance", type=float, default=0.55, help="Screen fraction 0.1-0.9 (default 0.55)")
    p_su.add_argument("--ms", type=int, default=300, help="Swipe duration in ms (default 300)")
    p_su.add_argument("--delay", type=float, default=0.35, help="Pause between scrolls in seconds (default 0.35)")

    p_key = sub.add_parser("key", help="Send semantic key (back, home, enter, ...) or Android keycode")
    p_key.add_argument("name", help="Key name or numeric keycode")

    for short_key in ("back", "home", "recents", "wake", "sleep"):
        sub.add_parser(short_key, help=f"Press {short_key} key")

    # Apps
    p_apps = sub.add_parser("apps", help="List installed app packages")
    p_apps.add_argument("-3", "--third-party", action="store_true", help="Only user-installed apps")
    p_apps.add_argument("-f", "--filter", help="Case-insensitive package name filter")

    p_open = sub.add_parser("open", help="Open app by package/fuzzy name, pkg/activity, or URL")
    p_open.add_argument("target", help="Package name, fuzzy app name, pkg/activity, or URL")
    p_open.add_argument("--dismiss", action="store_true", help="Wait briefly and auto-dismiss startup popups")
    p_open.add_argument("--allow-permissions", action="store_true", help="Allow OS permission prompts when --dismiss is set")

    p_close = sub.add_parser("close", help="Force-stop an app package")
    p_close.add_argument("package", help="Package name to force-stop")

    p_dismiss = sub.add_parser(
        "dismiss",
        aliases=["popup", "unblock"],
        help="Detect and dismiss popups, promo banners, modals, or dialogs",
    )
    p_dismiss.add_argument("--max", type=int, default=3, help="Max stacked popups to dismiss (default 3)")
    p_dismiss.add_argument("--allow-permissions", action="store_true", help="Also accept Android runtime permission prompts")
    p_dismiss.add_argument("--dry-run", action="store_true", help="Detect popups without tapping")

    # Sync & macros
    p_wait = sub.add_parser("wait", help="Wait until UI element appears (or disappears with --gone)")
    p_wait.add_argument("query", help="Element query (text, id:..., desc:..., role:...)")
    p_wait.add_argument("--timeout", type=float, default=10.0, help="Timeout in seconds (default 10)")
    p_wait.add_argument("--interval", type=float, default=0.6, help="Poll interval in seconds (default 0.6)")
    p_wait.add_argument("--gone", action="store_true", help="Wait for element to disappear")

    p_run = sub.add_parser("run", help="Run a JSON sequence of actions from a file or '-' (stdin)")
    p_run.add_argument("script", help="Path to JSON step list, or '-' to read JSON from stdin")

    p_do = sub.add_parser("do", help="Chain multiple agb subcommands in a single process (zero startup tax)")
    p_do.add_argument("steps", nargs="+", help='Quoted subcommands, e.g. "tap e5" "pause 1.5" "type hi -t id:entry"')

    p_pause = sub.add_parser("pause", aliases=["delay"], help="Sleep N seconds (useful inside `agb do`; distinct from `agb sleep` lock key)")
    p_pause.add_argument("seconds", type=float, help="Seconds to pause (e.g. 1.5)")

    sub.add_parser("mcp", help="Run built-in stdio MCP (Model Context Protocol) server for AI clients")

    p_ka = sub.add_parser(
        "keep-awake",
        aliases=["awake", "stayon", "antisleep"],
        help="Prevent Android device from sleeping during automation (`on` | `off` | `status`)",
    )
    p_ka.add_argument(
        "keep_awake_action",
        nargs="?",
        default="on",
        choices=["on", "off", "status"],
        help="on (default) | off | status",
    )
    p_ka.add_argument("--no-wake", action="store_true", help="Do not send WAKEUP keyevent when enabling")

    # Headless hidden virtual display
    p_hl = sub.add_parser(
        "headless",
        aliases=["vd"],
        help="Run apps on a hidden Android virtual display (main phone screen stays untouched)",
    )
    hl_sub = p_hl.add_subparsers(dest="headless_action", metavar="<action>")

    p_hls = hl_sub.add_parser("start", help="Create hidden virtual display via scrcpy --new-display")
    p_hls.add_argument("--size", default="720x1544", help="Virtual display WxH (default 720x1544)")
    p_hls.add_argument("--dpi", type=int, default=320, help="Virtual display DPI (default 320)")
    p_hls.add_argument(
        "--show",
        "--window",
        "--preview",
        dest="show",
        action="store_true",
        help="Show the hidden virtual display live on your PC via a scrcpy window (phone screen stays untouched)",
    )
    p_hls.add_argument("--fps", type=int, default=0, help="Max FPS for scrcpy virtual display (default 30 with --show, 1 hidden)")
    p_hls.add_argument(
        "--keep-awake",
        "--anti-sleep",
        dest="keep_awake",
        action="store_true",
        help="Prevent phone from sleeping during headless session (auto-restores on `agb headless stop`)",
    )

    p_hlshow = hl_sub.add_parser(
        "show",
        aliases=["preview", "watch"],
        help="Open a live scrcpy PC window for the headless virtual display (starts headless if inactive)",
    )
    p_hlshow.add_argument("--size", default="720x1544", help="Virtual display WxH if starting new (default 720x1544)")
    p_hlshow.add_argument("--dpi", type=int, default=320, help="Virtual display DPI if starting new (default 320)")
    p_hlshow.add_argument("--fps", type=int, default=30, help="Max FPS for scrcpy preview window (default 30)")

    hl_sub.add_parser("stop", help="Stop hidden virtual display and return to main display 0")
    hl_sub.add_parser("status", help="Show active hidden virtual display status")
    hl_sub.add_parser("displays", help="List all Android displays on the device")

    # Persistent RPC daemon (auto-started on demand)
    p_daemon = sub.add_parser("daemon", help="Manage persistent on-device RPC daemon")
    p_daemon.add_argument(
        "daemon_action",
        choices=["start", "stop", "restart", "status"],
        help="start | stop | restart | status",
    )
    p_daemon.add_argument("--port", type=int, default=0, help="Local forwarded TCP port (default: auto)")

    # Wireless ADB debugging
    p_wifi = sub.add_parser(
        "wifi",
        aliases=["wireless"],
        help="Wireless ADB debugging (enable over USB, Android 11+ pair, connect, disconnect, status)",
    )
    wifi_sub = p_wifi.add_subparsers(dest="wifi_action", metavar="<action>")

    p_we = wifi_sub.add_parser("enable", help="Switch USB device to Wi-Fi ADB (tcpip) and connect")
    p_we.add_argument("--port", type=int, default=5555, help="TCP port (default 5555)")

    p_wp = wifi_sub.add_parser("pair", help="Pair Android 11+ Wireless Debugging (<ip:port> <code>)")
    p_wp.add_argument("endpoint", help="Pairing IP:PORT shown on device")
    p_wp.add_argument("code", help="6-digit pairing code shown on device")

    p_wc = wifi_sub.add_parser("connect", help="Connect to wireless device (or last saved IP if omitted)")
    p_wc.add_argument("endpoint", nargs="?", help="Device IP or IP:PORT (default port 5555)")

    p_wd = wifi_sub.add_parser("disconnect", help="Disconnect wireless device (or all if omitted)")
    p_wd.add_argument("endpoint", nargs="?", help="Optional IP:PORT to disconnect")

    wifi_sub.add_parser("status", help="Show device Wi-Fi IP and active wireless/USB connections")

    # Passthrough
    p_shell = sub.add_parser("shell", help="Run raw adb shell command")
    p_shell.add_argument("cmd", nargs=argparse.REMAINDER, help="Shell command")

    p_adb = sub.add_parser("adb", help="Raw passthrough to underlying adb")
    p_adb.add_argument("args", nargs=argparse.REMAINDER, help="Raw adb arguments")

    return p


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    try:
        serial, as_json, cleaned_argv = _extract_global_flags(raw_argv)
    except AdbError as exc:
        if "--json" in raw_argv:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code

    parser = build_parser()
    if not cleaned_argv:
        parser.print_help()
        return 0

    # Handle raw `adb` passthrough before argparse touches flags like `-e`/`-d`/`-p`
    if cleaned_argv[0] == "adb":
        try:
            adb = AdbClient(serial=serial)
            proc = adb.raw(cleaned_argv[1:])
            if proc.stdout:
                sys.stdout.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            return proc.returncode
        except AdbError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return exc.exit_code

    args = parser.parse_args(cleaned_argv)
    if args.serial:
        serial = args.serial
    if args.json:
        as_json = True

    try:
        cmd = args.command

        if cmd == "doctor":
            res = run_doctor(serial=serial)
            lines = [f"[{c['status'].upper():4s}] {c['name']}: {c['detail']}" for c in res["checks"]]
            _emit({"ok": res["healthy"], **res}, as_json=as_json, text="\n".join(lines))
            return 0 if res["healthy"] else 1

        if cmd in {"pause", "delay"}:
            secs = max(0.0, float(args.seconds))
            time.sleep(secs)
            _emit({"ok": True, "action": "pause", "seconds": secs}, as_json=as_json, text=f"paused {secs:g}s")
            return 0

        if cmd == "mcp":
            return serve_stdio()

        if cmd == "find" and args.cached:
            snap = load_latest_snapshot(serial)
            if snap is not None:
                matches = find_elements(snap, args.query)
                payload = {
                    "ok": True,
                    "query": args.query,
                    "count": len(matches),
                    "matches": [e.to_dict() for e in matches],
                }
                lines = [e.format_line() for e in matches] or [f"No elements matching {args.query!r}"]
                _emit(payload, as_json=as_json, text="\n".join(lines))
                return 0 if matches else 1

        if cmd == "do":
            step_results: list[dict[str, Any]] = []
            for idx, step_str in enumerate(args.steps, start=1):
                tokens = shlex.split(step_str)
                if not tokens:
                    continue
                if tokens[0] == "do":
                    raise AdbError("Nested `do` commands are not allowed.", exit_code=2)
                sub_argv: list[str] = []
                if serial:
                    sub_argv.extend(["-s", serial])
                if as_json:
                    sub_argv.append("--json")
                sub_argv.extend(tokens)
                rc = main(sub_argv)
                step_results.append({"step": idx, "command": step_str, "exit_code": rc})
                if rc != 0:
                    return rc
            return 0

        adb = AdbClient(serial=serial)

        if cmd == "devices":
            devs = adb.list_devices()
            payload = {"ok": True, "devices": [d.to_dict() for d in devs]}
            lines = [
                f"{d.serial}\t{d.state}\tmodel={d.model or '-'}\tdevice={d.device or '-'}"
                for d in devs
            ]
            _emit(payload, as_json=as_json, text="\n".join(lines) if lines else "No devices connected.")
            return 0

        if cmd == "state":
            st = get_device_state(adb)
            fg = st["foreground"]["component"] or "(unknown)"
            text = (
                f"device={st['serial']} ({st['model']}, Android {st['android']} SDK {st['sdk']})\n"
                f"screen={st['screen'][0]}x{st['screen'][1]} display={st['display']} wake={st['wakefulness']} "
                f"battery={st['battery']}% keyboard={'open' if st['keyboard_visible'] else 'closed'}\n"
                f"foreground={fg}"
            )
            _emit({"ok": True, **st}, as_json=as_json, text=text)
            return 0

        if cmd == "current":
            cur = get_current_activity(adb)
            _emit({"ok": True, **cur}, as_json=as_json, text=cur["component"] or "(unknown)")
            return 0

        if cmd in {"snapshot", "snap"}:
            snap = capture_snapshot(
                adb,
                interactive_only=args.interactive,
                include_all=args.all,
                max_elements=args.max,
                tail=args.tail,
                compressed=args.compressed,
                save=True,
            )
            header = (
                f"# snapshot serial={snap.serial} pkg={snap.package or '-'} elements={len(snap.elements)}"
                + (
                    f" truncated=true (total={snap.total_elements}, hint: use --tail for modals/bottom sheets)"
                    if snap.truncated and not args.tail
                    else ""
                )
                + (" webview_opaque=true (hint: use `agb inspect` for indra-ocr)" if snap.webview_opaque else "")
            )
            lines = [header, *(e.format_line() for e in snap.elements)]
            _emit({"ok": True, **snap.to_dict()}, as_json=as_json, text="\n".join(lines))
            return 0

        if cmd in {"inspect", "ocr", "see"}:
            force_ocr = bool(args.ocr or cmd == "ocr")
            res = inspect_screen(
                adb,
                force_ocr=force_ocr,
                interactive_only=args.interactive,
                include_all=args.all,
                max_elements=args.max,
                tail=args.tail,
                min_conf=args.min_conf,
            )
            mode = res["mode"]
            if mode in {"ui_tree", "indra_ocr"}:
                snap = res["snapshot"]
                cap = res.get("captcha")
                header = (
                    f"# inspect mode={mode} serial={snap.serial} pkg={snap.package or '-'} elements={len(snap.elements)}"
                    + (f" captcha_detected={cap!r} (human action required)" if cap else "")
                )
                lines = [header, *(e.format_line() for e in snap.elements)]
                _emit(
                    {"ok": True, "mode": mode, "captcha": cap, **snap.to_dict()},
                    as_json=as_json,
                    text="\n".join(lines),
                )
                return 0
            fb = res["fallback"]
            cap = res.get("captcha")
            text = (
                f"# inspect mode=screenshot_fallback ocr_error={res.get('ocr_error', '')}"
                + (f" captcha_detected={cap!r} (human action required)" if cap else "")
                + f"\nsaved={fb['path']} size={fb['width']}x{fb['height']} grid=on"
            )
            _emit(
                {"ok": True, "mode": mode, "captcha": cap, "ocr_error": res.get("ocr_error", ""), "fallback": fb},
                as_json=as_json,
                text=text,
            )
            return 0

        if cmd == "find":
            serial_id = adb.resolve_serial()
            snap = load_snapshot(serial_id) if args.cached else None
            if snap is None:
                snap = capture_snapshot(adb, save=True)
            matches = find_elements(snap, args.query)
            payload = {
                "ok": True,
                "query": args.query,
                "count": len(matches),
                "matches": [m.to_dict() for m in matches],
            }
            lines = [m.format_line() for m in matches]
            _emit(payload, as_json=as_json, text="\n".join(lines) if lines else f"No matches for {args.query!r}")
            return 0 if matches else 1

        if cmd in {"screenshot", "shot"}:
            snap = None
            if args.annotate:
                snap = capture_snapshot(adb, save=True)
            info = save_screenshot(
                adb,
                out_path=args.out,
                annotate_snapshot=snap,
                interactive_only=not args.all,
                max_width=args.max_width,
                grid=args.grid,
                grid_step=args.grid_step,
            )
            if snap is not None:
                info["snapshot_elements"] = len(snap.elements)
            text = (
                f"saved={info['path']} size={info['width']}x{info['height']}"
                + (f" annotated={info['annotated_elements']}" if info["annotated"] else "")
                + (" grid=on" if info["grid"] else "")
            )
            _emit({"ok": True, **info}, as_json=as_json, text=text)
            return 0

        if cmd in {"notifications", "notifs"}:
            notifs = get_notifications(adb, limit=args.limit)
            lines = [
                f"[{n['package']}] {n['title']}: {n['text']}".strip(": ")
                for n in notifs
            ]
            _emit(
                {"ok": True, "count": len(notifs), "notifications": notifs},
                as_json=as_json,
                text="\n".join(lines) if lines else "No active notifications.",
            )
            return 0

        if cmd in {"clipboard", "clip"}:
            res = clipboard_op(adb, set_text=args.text)
            text = res["text"] if res["op"] == "get" else f"clipboard set ({len(res['text'])} chars)"
            _emit({"ok": True, **res}, as_json=as_json, text=text)
            return 0

        if cmd in {"logs", "logcat"}:
            res = get_app_logs(
                adb,
                package=args.pkg,
                tail=args.tail,
                level=args.level,
                grep=args.grep,
                clear=args.clear,
            )
            if res.get("cleared"):
                text = "logcat buffer cleared"
            else:
                text = "\n".join(res["lines"]) if res["lines"] else "No matching log lines."
            _emit({"ok": True, **res}, as_json=as_json, text=text)
            return 0

        if cmd == "tap":
            res = tap(adb, args.target, fresh=args.fresh, index=args.index)
            elem = res["element"]
            label = f" {elem['ref']} {elem['text'] or elem['content_desc'] or elem['short_id']}" if elem else ""
            _emit({"ok": True, **res}, as_json=as_json, text=f"tapped ({res['x']},{res['y']}){label}")
            return 0

        if cmd == "longpress":
            res = longpress(adb, args.target, duration_ms=args.ms, fresh=args.fresh, index=args.index)
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text=f"longpressed ({res['x']},{res['y']}) {res['duration_ms']}ms",
            )
            return 0

        if cmd == "type":
            res = type_text(
                adb,
                args.text,
                target=args.target,
                clear=args.clear,
                enter=args.enter,
                hide_kb=args.hide_keyboard,
                fresh=args.fresh,
            )
            suffix = " (keyboard hidden)" if res.get("keyboard_hidden") else ""
            _emit({"ok": True, **res}, as_json=as_json, text=f"typed {len(args.text)} chars{suffix}")
            return 0

        if cmd == "hide-keyboard":
            res = hide_keyboard(adb)
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text="keyboard hidden" if res["hidden"] else "keyboard already closed",
            )
            return 0

        if cmd == "swipe":
            res = swipe(adb, args.spec, duration_ms=args.ms, distance=args.distance, scroll_semantics=False)
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text=f"swiped {res['from']} -> {res['to']} ({res['duration_ms']}ms)",
            )
            return 0

        if cmd == "scroll":
            res = swipe(adb, args.direction, duration_ms=args.ms, distance=args.distance, scroll_semantics=True)
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text=f"scrolled {args.direction} ({res['from']} -> {res['to']})",
            )
            return 0

        if cmd == "scroll-until":
            res = scroll_until(
                adb,
                args.query,
                direction=args.direction,
                max_scrolls=args.max,
                distance=args.distance,
                duration_ms=args.ms,
                delay=args.delay,
            )
            el = res["element"]
            label = el["text"] or el["content_desc"] or el["short_id"]
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text=f"found {el['ref']} {label} after {res['scrolls']} scroll(s)",
            )
            return 0

        if cmd == "key":
            res = press_key(adb, args.name)
            _emit({"ok": True, **res}, as_json=as_json, text=f"key {res['key']}")
            return 0

        if cmd in {"back", "home", "recents", "wake", "sleep"}:
            res = press_key(adb, cmd)
            _emit({"ok": True, **res}, as_json=as_json, text=f"key {res['key']}")
            return 0

        if cmd == "apps":
            pkgs = list_apps(adb, third_party=args.third_party, query=args.filter)
            _emit(
                {"ok": True, "count": len(pkgs), "packages": pkgs},
                as_json=as_json,
                text="\n".join(pkgs) if pkgs else "No matching packages.",
            )
            return 0

        if cmd == "open":
            res = open_target(adb, args.target)
            target_label = res.get("package") or res.get("target")
            msg = f"opened {target_label}"
            if args.dismiss:
                time.sleep(2.5)
                d_res = dismiss_popups(adb, allow_permissions=args.allow_permissions)
                res["dismiss"] = d_res
                if d_res["count"]:
                    msg += f" (dismissed {d_res['count']} popup(s))"
            _emit({"ok": True, **res}, as_json=as_json, text=msg)
            return 0

        if cmd == "close":
            res = close_app(adb, args.package)
            _emit({"ok": True, **res}, as_json=as_json, text=f"closed {res['package']}")
            return 0

        if cmd in {"dismiss", "popup", "unblock"}:
            res = dismiss_popups(
                adb,
                max_attempts=args.max,
                allow_permissions=args.allow_permissions,
                dry_run=args.dry_run,
            )
            if res["count"] == 0:
                text = "no popups detected"
            else:
                verb = "detected" if args.dry_run else "dismissed"
                parts = [f"{d['ref']} ({d['reason']})" for d in res["dismissed"]]
                text = f"{verb} {res['count']} popup(s): " + ", ".join(parts)
            _emit({"ok": True, **res}, as_json=as_json, text=text)
            return 0

        if cmd == "wait":
            res = wait_for_element(
                adb,
                args.query,
                timeout=args.timeout,
                interval=args.interval,
                gone=args.gone,
            )
            if res["gone"]:
                msg = f"gone: {args.query!r} (attempts={res['attempts']})"
            else:
                el = res["element"]
                msg = f"found {el['ref']} {el['text'] or el['content_desc'] or el['short_id']} (attempts={res['attempts']})"
            _emit({"ok": True, **res}, as_json=as_json, text=msg)
            return 0

        if cmd == "run":
            res = run_script(adb, args.script)
            _emit(
                {"ok": True, **res},
                as_json=as_json,
                text=f"completed {res['completed']} steps from {res['script']}",
            )
            return 0

        if cmd == "daemon":
            act = args.daemon_action
            if act in {"start", "restart"}:
                res = start_daemon(
                    adb,
                    local_port=(args.port or None),
                    restart=(act == "restart"),
                )
                text = (
                    f"daemon {res['status']} serial={res['serial']} "
                    f"adb-tunnel -> device:{res['device_port']} "
                    f"(ping={res['ping_ms']}ms)"
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0
            if act == "stop":
                res = stop_daemon(adb)
                ocr_stopped = stop_ocr_server()
                res["ocr_stopped"] = ocr_stopped
                suffix = " + local ocr worker stopped" if ocr_stopped else ""
                _emit({"ok": True, **res}, as_json=as_json, text=f"daemon stopped serial={res['serial']}{suffix}")
                return 0
            if act == "status":
                res = daemon_status(adb)
                ocr_ok, ocr_ms = ping_ocr_server()
                res["ocr_worker"] = {"running": ocr_ok, "ping_ms": round(ocr_ms, 2) if ocr_ok else None}
                text = (
                    f"daemon running serial={res['serial']} transport={res.get('transport', 'adb')} device_port={res.get('device_port', 9008)} ping={res['ping_ms']}ms"
                    if res["running"]
                    else f"daemon stopped serial={res['serial']}"
                )
                text += f"\nocr_worker={'running (' + str(round(ocr_ms, 1)) + 'ms)' if ocr_ok else 'stopped'}"
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0 if res["running"] else 1

        if cmd in {"wifi", "wireless"}:
            wact = args.wifi_action or "status"
            if wact == "enable":
                res = wifi_enable(adb, port=args.port)
                text = (
                    f"wireless enabled: {res['endpoint']} ({res['output']})\n"
                    f"Safe to unplug USB. Use `agb -s {res['endpoint']} ...` if USB stays plugged in."
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0
            if wact == "pair":
                res = wifi_pair(adb, args.endpoint, args.code)
                _emit({"ok": True, **res}, as_json=as_json, text=res["output"] or f"paired {res['endpoint']}")
                return 0
            if wact == "connect":
                res = wifi_connect(adb, target=args.endpoint)
                _emit({"ok": True, **res}, as_json=as_json, text=res["output"] or f"connected {res['endpoint']}")
                return 0
            if wact == "disconnect":
                res = wifi_disconnect(adb, target=args.endpoint)
                _emit({"ok": True, **res}, as_json=as_json, text=res["output"] or f"disconnected {res['endpoint']}")
                return 0
            if wact == "status":
                res = wifi_status(adb)
                w_list = ", ".join(f"{d['serial']} ({d['state']})" for d in res["wireless_devices"]) or "none"
                u_list = ", ".join(f"{d['serial']} ({d['state']})" for d in res["usb_devices"]) or "none"
                text = (
                    f"device_ip={res['device_ip'] or '-'}\n"
                    f"wireless={w_list}\n"
                    f"usb={u_list}\n"
                    f"last_endpoint={res['last_endpoint'] or '-'}"
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0

        if cmd in {"keep-awake", "awake", "stayon", "antisleep"}:
            ka_act = args.keep_awake_action or "on"
            if ka_act == "status":
                res = get_keep_awake_status(adb)
                text = (
                    f"keep_awake={'on' if res['enabled'] else 'off'} "
                    f"(setting={res['stay_on_setting']} wakefulness={res['wakefulness'] or '-'})"
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0
            res = set_keep_awake(adb, enabled=(ka_act == "on"), wake=(not args.no_wake))
            text = "keep-awake enabled (anti-sleep ON)" if res["enabled"] else "keep-awake disabled (normal sleep restored)"
            _emit({"ok": True, **res}, as_json=as_json, text=text)
            return 0

        if cmd in {"headless", "vd"}:
            hact = args.headless_action or "status"
            if hact == "start":
                res = start_headless(
                    adb,
                    size=args.size,
                    dpi=args.dpi,
                    show=args.show,
                    max_fps=args.fps,
                    keep_awake=args.keep_awake,
                )
                win_note = " window=on (live on PC)" if res.get("show") else " window=off (invisible)"
                text = (
                    f"headless {res['status']} serial={res['serial']} "
                    f"display_id={res['display_id']} size={res.get('size', args.size)} dpi={res.get('dpi', args.dpi)} "
                    f"pid={res['pid']}{win_note}\n"
                    f"All subsequent `agb` commands now run on virtual display {res['display_id']} (phone main screen untouched). "
                    f"Run `agb headless stop` when finished."
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0
            if hact in {"show", "preview", "watch"}:
                res = show_headless(adb, size=args.size, dpi=args.dpi, max_fps=args.fps)
                text = (
                    f"headless {res['status']} on PC serial={res['serial']} "
                    f"display_id={res['display_id']} viewer_pid={res.get('viewer_pid', res['pid'])}"
                )
                _emit({"ok": True, **res}, as_json=as_json, text=text)
                return 0
            if hact == "stop":
                res = stop_headless(adb)
                _emit({"ok": True, **res}, as_json=as_json, text=f"headless stopped (display {res['display_id']})")
                return 0
            if hact == "displays":
                ds = list_displays(adb)
                lines = [
                    f"display={d['display_id']} name={d['name']!r} {d['width']}x{d['height']}@{d['dpi']}dpi virtual={d['virtual']}"
                    for d in ds
                ]
                _emit({"ok": True, "displays": ds}, as_json=as_json, text="\n".join(lines) or "No displays found.")
                return 0
            res = headless_status(adb)
            text = (
                f"headless active serial={res['serial']} display_id={res['display_id']} size={res['size']} "
                f"pid={res['pid']} window={'on' if res.get('window') else 'off'}"
                if res["active"]
                else f"headless inactive serial={res['serial']} (using main display 0)"
            )
            _emit({"ok": True, **res}, as_json=as_json, text=text)
            return 0 if res["active"] else 1

        if cmd == "shell":
            cmd_str = " ".join(args.cmd).strip()
            if not cmd_str:
                raise AdbError("Usage: agb shell <command>", exit_code=2)
            out = adb.shell(cmd_str, check=False)
            _emit({"ok": True, "stdout": out}, as_json=as_json, text=out.rstrip("\r\n"))
            return 0

        parser.print_help()
        return 0

    except AdbError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
