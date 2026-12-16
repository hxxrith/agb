"""High-level agent actions for controlling Android devices and apps."""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError, find_adb_binary
from .annotate import save_screenshot
from .fast import daemon_status, ensure_fast_client, find_u2_apk
from .headless import get_active_display_id, load_headless_meta, load_headless_meta
from .ocr import find_indra_ocr_binary, find_indra_python, inspect_screen, ping_ocr_server
from .popup import dismiss_popups
from .ui import (
    UiElement,
    UiSnapshot,
    capture_snapshot,
    find_elements,
    resolve_target,
)

KEY_MAP: dict[str, int] = {
    "home": 3,
    "back": 4,
    "call": 5,
    "endcall": 6,
    "up": 19,
    "down": 20,
    "left": 21,
    "right": 22,
    "center": 23,
    "volup": 24,
    "volume_up": 24,
    "voldown": 25,
    "volume_down": 25,
    "power": 26,
    "camera": 27,
    "clear": 28,
    "tab": 61,
    "space": 62,
    "enter": 66,
    "del": 67,
    "backspace": 67,
    "menu": 82,
    "search": 84,
    "play_pause": 85,
    "next": 87,
    "prev": 88,
    "esc": 111,
    "escape": 111,
    "forward_del": 112,
    "move_home": 122,
    "move_end": 123,
    "mute": 164,
    "recents": 187,
    "app_switch": 187,
    "sleep": 223,
    "wake": 224,
    "wakeup": 224,
    "paste": 279,
    "copy": 278,
    "cut": 277,
}

SWIPE_COORD_RE = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$")


def _escape_android_input_text(text: str) -> str:
    """Escape text for `adb shell input text <escaped>`."""
    # Android `input text` treats %s as space; shell metacharacters need backslash escaping
    special = set("\\\"'`$&|;<>()[]{}*?~#!")
    out: list[str] = []
    for ch in text:
        if ch == " ":
            out.append("%s")
        elif ch in special:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def get_current_activity(adb: AdbClient) -> dict[str, str]:
    """Return current foreground package and activity."""
    out = adb.shell(
        "dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity|ResumedActivity'",
        check=False,
    )
    # Example: mResumedActivity: ActivityRecord{165a9d1 u0 com.bbk.launcher2/.Launcher t2 d0}
    m = re.search(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.$./-]+)", out)
    if not m:
        out2 = adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'", check=False)
        m = re.search(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.$./-]+)", out2)
    if m:
        pkg = m.group(1)
        act = m.group(2)
        return {"package": pkg, "activity": act, "component": f"{pkg}/{act}"}
    return {"package": "", "activity": "", "component": ""}


def get_device_state(adb: AdbClient) -> dict[str, Any]:
    """Collect compact device state in minimal ADB round-trips."""
    serial = adb.resolve_serial()
    props_out = adb.shell(
        "echo MODEL=$(getprop ro.product.model);"
        "echo ANDROID=$(getprop ro.build.version.release);"
        "echo SDK=$(getprop ro.build.version.sdk);"
        "wm size;"
        "dumpsys power | grep -E 'mWakefulness=|Display Power: state=' | head -n 4;"
        "dumpsys battery | grep -E 'level:|status:|USB powered:|AC powered:' | head -n 6;"
        "dumpsys input_method | grep -E 'mInputShown=' | head -n 2",
        check=False,
    )

    model = ""
    android_ver = ""
    sdk = ""
    width, height = 0, 0
    wakefulness = ""
    display_state = ""
    battery_level: int | None = None
    keyboard_visible = False

    for line in props_out.splitlines():
        s = line.strip()
        if s.startswith("MODEL="):
            model = s.split("=", 1)[1].strip()
        elif s.startswith("ANDROID="):
            android_ver = s.split("=", 1)[1].strip()
        elif s.startswith("SDK="):
            sdk = s.split("=", 1)[1].strip()
        elif "Override size:" in s or ("Physical size:" in s and width == 0):
            m = re.search(r"(\d+)x(\d+)", s)
            if m:
                width, height = int(m.group(1)), int(m.group(2))
        elif "mWakefulness=" in s:
            m = re.search(r"mWakefulness=(\w+)", s)
            if m:
                wakefulness = m.group(1)
        elif "Display Power:" in s:
            m = re.search(r"state=(\w+)", s)
            if m:
                display_state = m.group(1)
        elif s.startswith("level:"):
            m = re.search(r"(\d+)", s)
            if m:
                battery_level = int(m.group(1))
        elif "mInputShown=" in s:
            keyboard_visible = "mInputShown=true" in s

    current = get_current_activity(adb)
    return {
        "serial": serial,
        "model": model,
        "android": android_ver,
        "sdk": sdk,
        "screen": [width, height],
        "wakefulness": wakefulness,
        "display": display_state,
        "battery": battery_level,
        "keyboard_visible": keyboard_visible,
        "foreground": current,
    }


def tap(adb: AdbClient, target: str, *, fresh: bool = False, index: int = 0) -> dict[str, Any]:
    x, y, elem = resolve_target(adb, target, fresh=fresh, index=index)
    did = get_active_display_id(adb._explicit_serial)
    if did and did > 0:
        adb.shell(f"input -d {did} tap {x} {y}")
    else:
        fc = ensure_fast_client(adb)
        fc.click(x, y)
    return {
        "action": "tap",
        "target": target,
        "x": x,
        "y": y,
        "display_id": did or 0,
        "element": elem.to_dict() if elem else None,
    }


def longpress(
    adb: AdbClient, target: str, *, duration_ms: int = 800, fresh: bool = False, index: int = 0
) -> dict[str, Any]:
    x, y, elem = resolve_target(adb, target, fresh=fresh, index=index)
    did = get_active_display_id(adb._explicit_serial)
    if did and did > 0:
        adb.shell(f"input -d {did} swipe {x} {y} {x} {y} {duration_ms}")
    else:
        fc = ensure_fast_client(adb)
        fc.swipe(x, y, x, y, duration_ms=duration_ms)
    return {
        "action": "longpress",
        "target": target,
        "x": x,
        "y": y,
        "duration_ms": duration_ms,
        "display_id": did or 0,
        "element": elem.to_dict() if elem else None,
    }


def press_key(adb: AdbClient, key: str) -> dict[str, Any]:
    k = key.strip().lower()
    did = get_active_display_id(adb._explicit_serial)
    dflag = f"-d {did} " if (did and did > 0) else ""
    if k.isdigit():
        code = int(k)
        key_name = k
    elif k in KEY_MAP:
        code = KEY_MAP[k]
        key_name = k
    elif k.upper().startswith("KEYCODE_"):
        adb.shell(f"input {dflag}keyevent {k.upper()}")
        return {"action": "key", "key": k.upper(), "code": None, "display_id": did or 0}
    else:
        known = ", ".join(sorted(KEY_MAP.keys()))
        raise AdbError(f"Unknown key {key!r}. Use a numeric keycode, KEYCODE_*, or one of: {known}")
    if did and did > 0:
        adb.shell(f"input -d {did} keyevent {code}")
    else:
        fc = ensure_fast_client(adb)
        fc.press_key_code(code)
    return {"action": "key", "key": key_name, "code": code, "display_id": did or 0}


def is_keyboard_visible(adb: AdbClient) -> bool:
    """Return True if the Android soft keyboard (IME) is currently shown."""
    out = adb.shell("dumpsys input_method | grep -E 'mInputShown=' | head -n 2", check=False)
    return "mInputShown=true" in out


def hide_keyboard(adb: AdbClient) -> dict[str, Any]:
    """Dismiss the soft keyboard only if it is currently visible (avoids stray Back nav)."""
    if is_keyboard_visible(adb):
        fc = ensure_fast_client(adb)
        fc.press_key_code(KEY_MAP["back"])
        time.sleep(0.2)
        return {"action": "hide_keyboard", "hidden": True}
    return {"action": "hide_keyboard", "hidden": False}


def type_text(
    adb: AdbClient,
    text: str,
    *,
    target: str | None = None,
    clear: bool = False,
    enter: bool = False,
    hide_kb: bool = False,
    fresh: bool = False,
) -> dict[str, Any]:
    tapped: dict[str, Any] | None = None
    if target:
        tapped = tap(adb, target, fresh=fresh)
        time.sleep(0.25)

    fc = ensure_fast_client(adb)
    did = get_active_display_id(adb._explicit_serial)
    dflag = f"-d {did} " if (did and did > 0) else ""
    method = "adb_input"

    if clear:
        cleared = False
        if not (did and did > 0):
            try:
                cleared = fc.clear_text({"focused": True})
            except AdbError:
                cleared = False
        if not cleared:
            adb.shell(f"input {dflag}keyevent 123")
            adb.shell(f"input {dflag}keycombination 113 29", check=False)
            adb.shell(f"input {dflag}keyevent 67")
            adb.shell(f"input {dflag}keyevent --longpress 67", check=False)

    if text:
        # Prefer uiautomator2 RPC setText on main display (exact, zero dropped chars, full Unicode/emoji).
        # On headless virtual displays (did > 0), route via shared clipboard + `input -d <did> keyevent PASTE`
        # to avoid `input -d <did> text` dropping characters on busy/hybrid apps.
        needs_unicode = not text.isascii() or "\n" in text
        typed_ok = False
        if not (did and did > 0) and (needs_unicode or clear or len(text) > 3):
            try:
                typed_ok = fc.set_text(text, {"focused": True})
                if typed_ok:
                    method = "rpc_set_text"
            except AdbError:
                typed_ok = False

        if not typed_ok and (needs_unicode or len(text) > 3):
            # Clipboard paste avoids `adb shell input text` dropping characters on busy/hybrid apps
            try:
                if fc.set_clipboard(text):
                    if did and did > 0:
                        adb.shell(f"input -d {did} keyevent {KEY_MAP['paste']}")
                    else:
                        fc.press_key_code(KEY_MAP["paste"])
                    typed_ok = True
                    method = "clipboard_paste"
            except AdbError:
                typed_ok = False

        if not typed_ok:
            escaped = _escape_android_input_text(text)
            adb.shell(f"input {dflag}text {escaped}")
            method = "adb_input"

    if enter:
        did = get_active_display_id(adb._explicit_serial)
        if did and did > 0:
            adb.shell(f"input -d {did} keyevent {KEY_MAP['enter']}")
        else:
            fc.press_key_code(KEY_MAP["enter"])

    kb_hidden = False
    if hide_kb:
        kb_hidden = hide_keyboard(adb)["hidden"]

    return {
        "action": "type",
        "text": text,
        "target": target,
        "tapped": tapped,
        "cleared": clear,
        "enter": enter,
        "method": method,
        "keyboard_hidden": kb_hidden,
    }


_SCREEN_SIZE_CACHE: dict[str, tuple[int, int]] = {}


def _get_screen_size(adb: AdbClient, did: int | None) -> tuple[int, int]:
    """Resolve screen (w, h) using headless metadata or in-process cache to avoid redundant RPC round-trips."""
    if did and did > 0:
        meta = load_headless_meta(adb._explicit_serial)
        size_str = str((meta or {}).get("size") or "")
        m = re.match(r"^\s*(\d+)\s*x\s*(\d+)\s*$", size_str, re.I)
        if m:
            return int(m.group(1)), int(m.group(2))

    fc = ensure_fast_client(adb)
    cache_key = f"{fc.serial or adb._explicit_serial or 'default'}:{did or 0}"
    if cache_key in _SCREEN_SIZE_CACHE:
        return _SCREEN_SIZE_CACHE[cache_key]

    info = fc.device_info()
    w = int(info.get("displayWidth", 0))
    h = int(info.get("displayHeight", 0))
    if w <= 0 or h <= 0:
        w, h = adb.screen_size()
    if w > 0 and h > 0:
        _SCREEN_SIZE_CACHE[cache_key] = (w, h)
    return w, h


def swipe(
    adb: AdbClient,
    spec: str,
    *,
    duration_ms: int = 300,
    distance: float = 0.6,
    scroll_semantics: bool = False,
) -> dict[str, Any]:
    """Swipe by direction (up/down/left/right) or raw x1,y1,x2,y2."""
    did = get_active_display_id(adb._explicit_serial)
    m = SWIPE_COORD_RE.match(spec)
    if m:
        x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    else:
        direction = spec.strip().lower()
        if scroll_semantics:
            # `scroll down` means view content further down -> drag finger UP
            flip = {"down": "up", "up": "down", "right": "left", "left": "right"}
            if direction not in flip:
                raise AdbError(f"Invalid scroll direction {spec!r}. Use: up, down, left, right.")
            direction = flip[direction]

        w, h = _get_screen_size(adb, did)
        frac = max(0.1, min(0.9, distance))
        cx, cy = w // 2, int(h * 0.48) if scroll_semantics else h // 2
        dx = int(w * frac / 2)
        dy = int(h * min(frac, 0.52) / 2) if scroll_semantics else int(h * frac / 2)

        if direction == "up":
            x1, y1, x2, y2 = cx, cy + dy, cx, cy - dy
        elif direction == "down":
            x1, y1, x2, y2 = cx, cy - dy, cx, cy + dy
        elif direction == "left":
            x1, y1, x2, y2 = cx + dx, cy, cx - dx, cy
        elif direction == "right":
            x1, y1, x2, y2 = cx - dx, cy, cx + dx, cy
        else:
            raise AdbError(
                f"Invalid swipe spec {spec!r}. Use up|down|left|right or x1,y1,x2,y2."
            )

    if did and did > 0:
        adb.shell(f"input -d {did} swipe {x1} {y1} {x2} {y2} {duration_ms}")
    else:
        fc = ensure_fast_client(adb)
        fc.swipe(x1, y1, x2, y2, duration_ms=duration_ms)
    return {
        "action": "scroll" if scroll_semantics else "swipe",
        "spec": spec,
        "from": [x1, y1],
        "to": [x2, y2],
        "duration_ms": duration_ms,
        "display_id": did or 0,
    }


def list_apps(
    adb: AdbClient, *, third_party: bool = False, query: str | None = None
) -> list[str]:
    flag = "-3" if third_party else ""
    out = adb.shell(f"pm list packages {flag}".strip())
    pkgs: list[str] = []
    ql = (query or "").strip().lower()
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkg = line[len("package:") :].strip()
            if not ql or ql in pkg.lower():
                pkgs.append(pkg)
    pkgs.sort()
    return pkgs


def open_target(adb: AdbClient, target: str) -> dict[str, Any]:
    """Open a URL, package/activity component, exact package, or fuzzy package query.

    When headless mode is active (display_id > 0), launches directly onto the hidden virtual display.
    """
    t = target.strip()
    did = get_active_display_id(adb._explicit_serial)
    dflag = f"--display {did} " if (did and did > 0) else ""

    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", t):
        out = adb.shell(f'am start {dflag}-a android.intent.action.VIEW -d "{t}"')
        return {"action": "open", "kind": "url", "target": t, "display_id": did or 0, "output": out.strip()}

    if "/" in t and not t.startswith("/"):
        out = adb.shell(f"am start {dflag}-n {t}")
        return {"action": "open", "kind": "component", "target": t, "display_id": did or 0, "output": out.strip()}

    # Check exact or fuzzy package match
    all_pkgs = list_apps(adb)
    pkg = ""
    if t in all_pkgs:
        pkg = t
    else:
        tl = t.lower()
        matches = [p for p in all_pkgs if tl in p.lower()]
        suffix = [p for p in matches if p.lower().endswith("." + tl) or p.lower().endswith(tl)]
        if len(suffix) == 1:
            pkg = suffix[0]
        elif len(matches) == 1:
            pkg = matches[0]
        elif suffix:
            pkg = sorted(suffix, key=len)[0]
        elif matches:
            pkg = sorted(matches, key=len)[0]
        else:
            raise AdbError(f"No installed package matching {target!r}. Run `agb apps --filter {target}`.")

    if did and did > 0:
        resolved = adb.shell(
            f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {pkg}",
            check=False,
        )
        comp = next((ln.strip() for ln in resolved.splitlines() if "/" in ln), "")
        if not comp:
            raise AdbError(f"Package {pkg} has no launchable activity for headless display {did}.")
        out = adb.shell(f"am start --display {did} -n {comp}")
        return {"action": "open", "kind": "app", "package": pkg, "component": comp, "display_id": did, "output": out.strip()}

    out = adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", check=False)
    if "No activities found to run" in out:
        resolved = adb.shell(
            f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {pkg}",
            check=False,
        )
        comp = next((ln.strip() for ln in resolved.splitlines() if "/" in ln), "")
        if comp:
            out = adb.shell(f"am start -n {comp}")
        else:
            raise AdbError(f"Package {pkg} has no launchable activity.")

    return {"action": "open", "kind": "app", "package": pkg, "display_id": 0, "output": out.strip()}


def close_app(adb: AdbClient, package: str) -> dict[str, Any]:
    adb.shell(f"am force-stop {package}")
    return {"action": "close", "package": package}


def get_notifications(adb: AdbClient, *, limit: int = 25) -> list[dict[str, str]]:
    """Parse active notifications from dumpsys notification."""
    out = adb.shell("dumpsys notification --noredact", check=False)
    if "Unknown option" in out or not out.strip():
        out = adb.shell("dumpsys notification", check=False)

    notifs: list[dict[str, str]] = []
    cur: dict[str, str] | None = None

    for raw in out.splitlines():
        line = raw.strip()
        m_rec = re.match(r"NotificationRecord\([^)]*pkg=([^\s]+)[^)]*key=([^\s)]+)", line)
        if m_rec:
            if cur and (cur.get("title") or cur.get("text")):
                notifs.append(cur)
                if len(notifs) >= limit:
                    break
            cur = {"package": m_rec.group(1), "key": m_rec.group(2), "title": "", "text": ""}
            continue
        if cur is None:
            continue
        if line.startswith("android.title="):
            cur["title"] = _clean_notif_val(line.split("=", 1)[1])
        elif line.startswith("android.text="):
            cur["text"] = _clean_notif_val(line.split("=", 1)[1])
        elif line.startswith("android.bigText=") and not cur["text"]:
            cur["text"] = _clean_notif_val(line.split("=", 1)[1])

    if cur and (cur.get("title") or cur.get("text")) and len(notifs) < limit:
        notifs.append(cur)

    return notifs


def _clean_notif_val(val: str) -> str:
    # Strip Java type wrappers like String (foo) or SpannableString (foo)
    m = re.match(r"^[A-Za-z0-9_$.]+\s*\((.*)\)$", val.strip())
    return m.group(1).strip() if m else val.strip()


def clipboard_op(adb: AdbClient, set_text: str | None = None) -> dict[str, Any]:
    """Read or set clipboard via fast RPC daemon first, falling back to Android `cmd clipboard`."""
    try:
        fc = ensure_fast_client(adb)
        if set_text is not None:
            if fc.set_clipboard(set_text):
                return {"action": "clipboard", "op": "set", "text": set_text, "method": "rpc"}
        else:
            val = fc.get_clipboard()
            return {"action": "clipboard", "op": "get", "text": val, "method": "rpc"}
    except AdbError:
        pass

    if set_text is not None:
        safe = set_text.replace("'", "'\"'\"'")
        out = adb.shell(f"cmd clipboard set '{safe}'", check=False)
        if "Unknown command" in out or "Can't find service" in out or "not found" in out.lower():
            raise AdbError(
                f"Device Android shell does not support `cmd clipboard set`: {out.strip()}"
            )
        return {"action": "clipboard", "op": "set", "text": set_text, "method": "cmd"}

    out = adb.shell("cmd clipboard get", check=False)
    if "Unknown command" in out or "Can't find service" in out or "not found" in out.lower():
        raise AdbError(
            f"Device Android shell does not support `cmd clipboard get` on this Android version: {out.strip()}"
        )
    return {"action": "clipboard", "op": "get", "text": out.strip(), "method": "cmd"}


def get_app_logs(
    adb: AdbClient,
    *,
    package: str | None = None,
    tail: int = 40,
    level: str = "W",
    grep: str | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Fetch filtered logcat output (scoped to a package PID when provided, or warnings/errors by default)."""
    if clear:
        adb.shell("logcat -c", check=False)
        return {"action": "logs", "cleared": True, "lines": [], "count": 0}

    lvl = level.strip().upper()[:1]
    if lvl not in {"V", "D", "I", "W", "E", "F"}:
        raise AdbError(f"Invalid log level {level!r}. Use V, D, I, W, E, or F.", exit_code=2)

    pid: str | None = None
    if package:
        pid_out = adb.shell(f"pidof -s {package} 2>/dev/null || true", check=False).strip()
        if pid_out.isdigit():
            pid = pid_out

    if pid:
        cmd = f"logcat -d -v time --pid={pid} *:{lvl}"
    else:
        cmd = f"logcat -d -v time *:{lvl}"

    raw = adb.shell(cmd, timeout=20.0, check=False)
    lines = [ln for ln in raw.splitlines() if ln.strip() and not ln.startswith("--------- beginning of")]

    if package and not pid:
        pl = package.lower()
        lines = [ln for ln in lines if pl in ln.lower()]

    if grep:
        gl = grep.lower()
        lines = [ln for ln in lines if gl in ln.lower()]

    if tail > 0 and len(lines) > tail:
        lines = lines[-tail:]

    return {
        "action": "logs",
        "package": package or "",
        "pid": pid,
        "level": lvl,
        "count": len(lines),
        "lines": lines,
    }


def run_doctor(serial: str | None = None) -> dict[str, Any]:
    """Run a comprehensive health check of ADB, device, fast RPC daemon, indra-ocr, Pillow, and u2.apk."""
    checks: list[dict[str, Any]] = []
    ok_all = True

    # 1. ADB binary
    adb_bin = ""
    try:
        adb_bin = find_adb_binary()
        checks.append({"name": "adb", "status": "ok", "detail": adb_bin})
    except AdbError as exc:
        ok_all = False
        checks.append({"name": "adb", "status": "fail", "detail": str(exc)})

    # 2. u2.apk (core fast RPC engine)
    try:
        u2_path = find_u2_apk()
        checks.append({"name": "u2_apk", "status": "ok", "detail": str(u2_path)})
    except AdbError as exc:
        ok_all = False
        checks.append({"name": "u2_apk", "status": "fail", "detail": str(exc)})

    # 3. Devices & on-device RPC daemon
    if adb_bin:
        try:
            adb = AdbClient(serial=serial, adb_path=adb_bin)
            devs = adb.list_devices()
            online = [d for d in devs if d.state == "device"]
            if online:
                summary = ", ".join(f"{d.serial} ({d.model or d.device or 'wifi'})" for d in online)
                checks.append({"name": "device", "status": "ok", "detail": summary})
                try:
                    dst = daemon_status(adb)
                    if dst["running"]:
                        endpoint = (
                            f"adb-tunnel -> device:{dst.get('device_port', 9008)}"
                            if not dst.get("local_port")
                            else f"127.0.0.1:{dst['local_port']}"
                        )
                        checks.append(
                            {
                                "name": "rpc_daemon",
                                "status": "ok",
                                "detail": f"{endpoint} (ping={dst['ping_ms']}ms)",
                            }
                        )
                    else:
                        checks.append(
                            {
                                "name": "rpc_daemon",
                                "status": "warn",
                                "detail": "stopped (auto-starts on first UI/input call)",
                            }
                        )
                except AdbError as exc:
                    checks.append({"name": "rpc_daemon", "status": "warn", "detail": str(exc)})
            else:
                checks.append(
                    {
                        "name": "device",
                        "status": "warn",
                        "detail": "no online devices (connect USB or run `agb wifi connect`)",
                    }
                )
        except AdbError as exc:
            checks.append({"name": "device", "status": "warn", "detail": str(exc)})

    # 4. indra-ocr CLI / Python + warm local OCR worker
    ocr_bin = find_indra_ocr_binary()
    ocr_py = find_indra_python()
    ocr_ok, ocr_ms = ping_ocr_server()
    if ocr_ok:
        checks.append({"name": "indra_ocr", "status": "ok", "detail": f"warm worker running ({ocr_ms:.1f}ms)"})
    elif ocr_bin or ocr_py:
        checks.append(
            {
                "name": "indra_ocr",
                "status": "ok",
                "detail": f"installed ({ocr_bin or ocr_py}); warm worker auto-starts on `agb inspect`",
            }
        )
    else:
        checks.append(
            {
                "name": "indra_ocr",
                "status": "warn",
                "detail": "not installed (optional: pip install indra-ocr; falls back to gridded screenshot)",
            }
        )

    # 5. Pillow (optional vision/grid overlay)
    try:
        import PIL

        checks.append({"name": "pillow", "status": "ok", "detail": f"Pillow {PIL.__version__}"})
    except ImportError:
        checks.append(
            {
                "name": "pillow",
                "status": "warn",
                "detail": "not installed (optional: pip install Pillow for --annotate/--grid)",
            }
        )

    return {"action": "doctor", "healthy": ok_all, "checks": checks}


def wait_for_element(
    adb: AdbClient,
    query: str,
    *,
    timeout: float = 10.0,
    interval: float = 0.6,
    gone: bool = False,
) -> dict[str, Any]:
    """Poll UI hierarchy until an element matching `query` appears (or disappears if `gone=True`)."""
    deadline = time.monotonic() + timeout
    attempts = 0
    while True:
        attempts += 1
        snap = capture_snapshot(adb, save=True)
        matches = find_elements(snap, query)
        if gone and not matches:
            return {
                "action": "wait",
                "query": query,
                "gone": True,
                "matched": True,
                "attempts": attempts,
            }
        if not gone and matches:
            return {
                "action": "wait",
                "query": query,
                "gone": False,
                "matched": True,
                "attempts": attempts,
                "element": matches[0].to_dict(),
            }
        if time.monotonic() >= deadline:
            cond = "disappear" if gone else "appear"
            raise AdbError(f"Timed out after {timeout:.1f}s waiting for {query!r} to {cond}")
        time.sleep(interval)


def scroll_until(
    adb: AdbClient,
    query: str,
    *,
    direction: str = "down",
    max_scrolls: int = 10,
    distance: float = 0.55,
    duration_ms: int = 300,
    delay: float = 0.35,
) -> dict[str, Any]:
    """Scroll in a single process over the fast RPC daemon until an element matching `query` appears."""
    fc = ensure_fast_client(adb)
    for scroll_idx in range(max_scrolls + 1):
        snap = capture_snapshot(adb, save=True, fast=fc)
        matches = find_elements(snap, query)
        if matches:
            return {
                "action": "scroll_until",
                "query": query,
                "direction": direction,
                "scrolls": scroll_idx,
                "found": True,
                "element": matches[0].to_dict(),
            }
        if scroll_idx >= max_scrolls:
            break
        swipe(adb, direction, duration_ms=duration_ms, distance=distance, scroll_semantics=True)
        if delay > 0:
            time.sleep(delay)

    raise AdbError(
        f"Element matching {query!r} not found after {max_scrolls} scroll(s) {direction}."
    )


def run_script(adb: AdbClient, script_path: str | Path) -> dict[str, Any]:
    """Execute a JSON list of actions sequentially (pass '-' to read JSON from stdin)."""
    if str(script_path) == "-":
        raw_text = sys.stdin.read()
        label = "<stdin>"
    else:
        p = Path(script_path)
        if not p.is_file():
            raise AdbError(f"Script file not found: {p}", exit_code=2)
        raw_text = p.read_text(encoding="utf-8")
        label = str(p)
    try:
        steps = json.loads(raw_text)
    except ValueError as exc:
        raise AdbError(f"Invalid JSON in {label}: {exc}", exit_code=2) from exc
    if not isinstance(steps, list):
        raise AdbError("Run script must be a JSON array of step objects.", exit_code=2)

    results: list[dict[str, Any]] = []
    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or "action" not in step:
            raise AdbError(f"Step {idx} must be an object with an 'action' key.", exit_code=2)
        act = str(step["action"]).lower()
        if act == "open":
            res = open_target(adb, str(step["target"]))
        elif act == "close":
            res = close_app(adb, str(step["target"]))
        elif act == "tap":
            res = tap(adb, str(step["target"]), fresh=bool(step.get("fresh", False)))
        elif act == "longpress":
            res = longpress(
                adb,
                str(step["target"]),
                duration_ms=int(step.get("ms", 800)),
                fresh=bool(step.get("fresh", False)),
            )
        elif act == "type":
            res = type_text(
                adb,
                str(step["text"]),
                target=step.get("target"),
                clear=bool(step.get("clear", False)),
                enter=bool(step.get("enter", False)),
                hide_kb=bool(step.get("hide_keyboard", False)),
            )
        elif act == "hide_keyboard":
            res = hide_keyboard(adb)
        elif act in {"swipe", "scroll"}:
            res = swipe(
                adb,
                str(step.get("direction") or step.get("spec")),
                duration_ms=int(step.get("ms", 300)),
                distance=float(step.get("distance", 0.6)),
                scroll_semantics=(act == "scroll"),
            )
        elif act in {"scroll_until", "scroll-until"}:
            res = scroll_until(
                adb,
                str(step["query"]),
                direction=str(step.get("direction", "down")),
                max_scrolls=int(step.get("max", 10)),
                distance=float(step.get("distance", 0.55)),
                duration_ms=int(step.get("ms", 300)),
                delay=float(step.get("delay", 0.35)),
            )
        elif act == "key":
            res = press_key(adb, str(step["key"]))
        elif act == "wait":
            res = wait_for_element(
                adb,
                str(step["query"]),
                timeout=float(step.get("timeout", 10.0)),
                interval=float(step.get("interval", 0.6)),
                gone=bool(step.get("gone", False)),
            )
        elif act == "sleep":
            secs = float(step.get("seconds", 1.0))
            time.sleep(secs)
            res = {"action": "sleep", "seconds": secs}
        elif act in {"snapshot", "snap"}:
            snap = capture_snapshot(
                adb,
                interactive_only=bool(step.get("interactive", False)),
                tail=bool(step.get("tail", False)),
                max_elements=int(step.get("max", 200)),
            )
            res = {"action": "snapshot", "count": len(snap.elements), "package": snap.package}
        elif act in {"inspect", "ocr", "see"}:
            ires = inspect_screen(
                adb,
                force_ocr=bool(step.get("ocr", act == "ocr")),
                interactive_only=bool(step.get("interactive", False)),
                max_elements=int(step.get("max", 200)),
            )
            res = {
                "action": "inspect",
                "mode": ires["mode"],
                "count": len(ires["snapshot"].elements) if ires.get("snapshot") else 0,
                "fallback": ires.get("fallback"),
            }
        elif act in {"dismiss", "popup", "unblock"}:
            res = dismiss_popups(
                adb,
                max_attempts=int(step.get("max", 3)),
                allow_permissions=bool(step.get("allow_permissions", False)),
                dry_run=bool(step.get("dry_run", False)),
            )
        elif act in {"screenshot", "shot"}:
            snap = capture_snapshot(adb) if step.get("annotate") else None
            res = save_screenshot(
                adb,
                out_path=step.get("out"),
                annotate_snapshot=snap,
                max_width=int(step.get("max_width", 0)),
            )
        else:
            raise AdbError(f"Step {idx}: unsupported action {act!r}", exit_code=2)
        results.append({"step": idx, **res})

    return {"script": label, "completed": len(results), "results": results}


def set_keep_awake(adb: AdbClient, *, enabled: bool = True, wake: bool = True) -> dict[str, Any]:
    """Enable or disable anti-sleep (`svc power stayon true|false`) so the device stays awake during tasks."""
    if enabled:
        adb.shell("svc power stayon true", check=False)
        if wake:
            adb.shell("input keyevent 224", check=False)
            adb.shell("wm dismiss-keyguard", check=False)
        return {"action": "keep_awake", "enabled": True, "woke": bool(wake)}
    adb.shell("svc power stayon false", check=False)
    return {"action": "keep_awake", "enabled": False, "woke": False}


def get_keep_awake_status(adb: AdbClient) -> dict[str, Any]:
    """Report current anti-sleep (`stay_on_while_plugged_in` / `mStayOn`) and wakefulness state."""
    out = adb.shell(
        "echo STAYON=$(settings get global stay_on_while_plugged_in);"
        "dumpsys power | grep -E 'mWakefulness=|mStayOn=' | head -n 4",
        check=False,
    )
    stay_setting = 0
    wakefulness = ""
    stay_active = False
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("STAYON="):
            raw = s.split("=", 1)[1].strip()
            if raw.isdigit():
                stay_setting = int(raw)
        elif "mWakefulness=" in s:
            m = re.search(r"mWakefulness=(\w+)", s)
            if m:
                wakefulness = m.group(1)
        elif "mStayOn=" in s:
            stay_active = "mStayOn=true" in s
    enabled = bool(stay_active or stay_setting > 0)
    return {
        "action": "keep_awake_status",
        "enabled": enabled,
        "stay_on_setting": stay_setting,
        "wakefulness": wakefulness,
    }
