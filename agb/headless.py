"""Headless hidden virtual display manager for agb (via scrcpy --new-display --no-window)."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError

DEFAULT_VIRTUAL_SIZE = "720x1544"
DEFAULT_VIRTUAL_DPI = 320


def _cache_dir() -> Path:
    base = Path(os.environ.get("AGB_CACHE_DIR") or (Path.home() / ".agb" / "cache"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _headless_meta_path(serial: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", serial)
    return _cache_dir() / f"{safe}.headless.json"


def find_scrcpy_binary() -> str:
    """Locate scrcpy executable via AGB_SCRCPY_PATH, PATH, or sibling of adb."""
    env_p = os.environ.get("AGB_SCRCPY_PATH")
    if env_p and os.path.isfile(env_p):
        return env_p
    found = shutil.which("scrcpy")
    if found:
        return found
    adb = shutil.which("adb")
    if adb:
        for name in ("scrcpy.exe", "scrcpy"):
            cand = Path(adb).resolve().parent / name
            if cand.is_file():
                return str(cand)
    raise AdbError(
        "scrcpy (>=3.0) not found on PATH. Install scrcpy (e.g. `winget install Genymobile.scrcpy`) or set AGB_SCRCPY_PATH.",
        exit_code=2,
    )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            errors="replace",
        )
        return str(pid) in (proc.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            errors="replace",
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def parse_displays_output(text: str) -> list[dict[str, Any]]:
    """Parse `dumpsys display` output into a list of active display descriptors."""
    # 1. Collect all DisplayDeviceInfo entries in order
    infos: list[dict[str, Any]] = []
    for m in re.finditer(
        r'DisplayDeviceInfo\{"([^"]+)":[^}]*?(\d+)\s*x\s*(\d+)[^}]*?density\s+(\d+)([^}]*)\}',
        text,
        re.S,
    ):
        name = m.group(1)
        w, h, dpi = int(m.group(2)), int(m.group(3)), int(m.group(4))
        tail = m.group(5)
        infos.append(
            {
                "name": name,
                "width": w,
                "height": h,
                "dpi": dpi,
                "virtual": "VIRTUAL" in tail or "scrcpy" in name.lower(),
            }
        )

    # 2. Collect all unique LogicalDisplay mDisplayId=N values in order
    ids: list[int] = []
    for m in re.finditer(r"\bmDisplayId=(\d+)", text):
        did = int(m.group(1))
        if did not in ids:
            ids.append(did)

    displays: list[dict[str, Any]] = []
    if ids and len(ids) == len(infos):
        for did, info in zip(ids, infos):
            displays.append({"display_id": did, **info, "virtual": info["virtual"] or did != 0})
    elif ids:
        # Pair id=0 with first non-virtual info, and id>0 with virtual infos
        virt_infos = [i for i in infos if i["virtual"]]
        main_infos = [i for i in infos if not i["virtual"]]
        v_idx = 0
        for did in ids:
            if did == 0 and main_infos:
                info = main_infos[0]
            elif did > 0 and v_idx < len(virt_infos):
                info = virt_infos[v_idx]
                v_idx += 1
            else:
                info = {"name": "main" if did == 0 else f"display-{did}", "width": 0, "height": 0, "dpi": 0, "virtual": did != 0}
            displays.append({"display_id": did, **info, "virtual": info["virtual"] or did != 0})
    elif infos:
        for idx, info in enumerate(infos):
            displays.append({"display_id": idx, **info})

    displays.sort(key=lambda d: d["display_id"])
    return displays


def list_displays(adb: AdbClient) -> list[dict[str, Any]]:
    out = adb.shell("dumpsys display", timeout=15.0, check=False)
    return parse_displays_output(out)


def load_headless_meta(serial: str | None = None) -> dict[str, Any] | None:
    if isinstance(serial, str) and serial:
        p = _headless_meta_path(serial)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    files = list(_cache_dir().glob("*.headless.json"))
    if len(files) == 1:
        try:
            return json.loads(files[0].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return None


def get_active_display_id(serial: str | None = None) -> int | None:
    """Return active headless virtual display ID (from AGB_DISPLAY env or active headless session), else None."""
    env_d = os.environ.get("AGB_DISPLAY")
    if env_d is not None and env_d.strip() != "":
        try:
            did = int(env_d.strip())
            return did if did > 0 else None
        except ValueError:
            return None

    meta = load_headless_meta(serial)
    if not meta:
        return None
    pid = int(meta.get("pid", 0) or 0)
    did = int(meta.get("display_id", 0) or 0)
    if did > 0:
        if pid == 0 or _pid_alive(pid):
            return did
        raise AdbError(
            f"Headless virtual display (display_id={did}, pid={pid}) exited unexpectedly — "
            "refusing to fall back to main phone screen (display 0). "
            "Run `agb headless start` to restart headless mode or `agb headless stop` to return to display 0.",
            exit_code=2,
        )
    return None


def start_headless(
    adb: AdbClient,
    *,
    size: str = DEFAULT_VIRTUAL_SIZE,
    dpi: int = DEFAULT_VIRTUAL_DPI,
    show: bool = False,
    max_fps: int = 0,
    keep_awake: bool = False,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Create a hidden virtual display via scrcpy --new-display (optionally with a live PC preview window)."""
    serial = adb.resolve_serial()
    existing = load_headless_meta(serial)
    if existing and _pid_alive(int(existing.get("pid", 0) or 0)):
        cur_displays = list_displays(adb)
        if any(d["display_id"] == int(existing.get("display_id", -1)) for d in cur_displays):
            if show and not existing.get("show"):
                vpid = int(existing.get("viewer_pid", 0) or 0)
                if not (vpid > 0 and _pid_alive(vpid)):
                    return show_headless(adb, max_fps=(max_fps or 30))
            return {
                "action": "headless_start",
                "status": "already_running",
                "serial": serial,
                "display_id": int(existing["display_id"]),
                "pid": int(existing["pid"]),
                "size": existing.get("size", size),
                "dpi": int(existing.get("dpi", dpi)),
                "show": bool(existing.get("show", False) or _pid_alive(int(existing.get("viewer_pid", 0) or 0))),
            }

    scrcpy_bin = find_scrcpy_binary()
    before_ids = {d["display_id"] for d in list_displays(adb)}

    # Always own the virtual display with a detached background --no-window process so that
    # closing a PC preview window never kills the headless display or falls back to display 0.
    spec = f"{size}/{dpi}" if size else f"/{dpi}"
    null_sink = "NUL" if os.name == "nt" else "/dev/null"
    owner_fps = 1
    cmd = [
        scrcpy_bin,
        "-s",
        serial,
        f"--new-display={spec}",
        "--no-window",
        "--no-audio",
        f"--max-fps={owner_fps}",
        f"--record={null_sink}",
        "--record-format=mkv",
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    new_display: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AdbError(
                f"scrcpy exited early (rc={proc.returncode}) while creating virtual display."
            )
        cur = list_displays(adb)
        added = [d for d in cur if d["display_id"] not in before_ids and d["display_id"] > 0]
        if added:
            new_display = added[-1]
            break
        # Also accept an existing scrcpy virtual display if one was already present
        scrcpy_d = [d for d in cur if d["display_id"] > 0 and "scrcpy" in d["name"].lower()]
        if scrcpy_d:
            new_display = scrcpy_d[-1]
            break
        time.sleep(0.4)

    if new_display is None:
        _kill_pid(proc.pid)
        raise AdbError(
            f"Timed out after {timeout:.0f}s waiting for hidden virtual display to appear (requires Android 10+)."
        )

    if keep_awake:
        adb.shell("svc power stayon true", check=False)
        adb.shell("input keyevent 224", check=False)

    meta: dict[str, Any] = {
        "serial": serial,
        "display_id": int(new_display["display_id"]),
        "pid": proc.pid,
        "size": size,
        "dpi": dpi,
        "show": False,
        "keep_awake": bool(keep_awake),
        "started_at": time.time(),
    }
    _headless_meta_path(serial).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    if show:
        view_res = show_headless(adb, size=size, dpi=dpi, max_fps=(max_fps or 30))
        meta["viewer_pid"] = view_res.get("viewer_pid")
        meta["show"] = True
        return {"action": "headless_start", "status": "started", **meta}

    return {"action": "headless_start", "status": "started", **meta}


def show_headless(
    adb: AdbClient,
    *,
    size: str = DEFAULT_VIRTUAL_SIZE,
    dpi: int = DEFAULT_VIRTUAL_DPI,
    max_fps: int = 30,
) -> dict[str, Any]:
    """Open a live scrcpy PC window showing the active headless virtual display (starts headless if inactive)."""
    serial = adb.resolve_serial()
    meta = load_headless_meta(serial)
    if not meta or not _pid_alive(int(meta.get("pid", 0) or 0)):
        return start_headless(adb, size=size, dpi=dpi, show=True, max_fps=max_fps)

    did = int(meta.get("display_id", 0) or 0)
    if did <= 0:
        return start_headless(adb, size=size, dpi=dpi, show=True, max_fps=max_fps)

    vpid = int(meta.get("viewer_pid", 0) or 0)
    if meta.get("show") or (vpid > 0 and _pid_alive(vpid)):
        return {
            "action": "headless_show",
            "status": "already_showing",
            "serial": serial,
            "display_id": did,
            "pid": int(meta["pid"]),
            "viewer_pid": vpid if vpid > 0 else int(meta["pid"]),
            "show": True,
        }

    scrcpy_bin = find_scrcpy_binary()
    fps = int(max_fps) if max_fps > 0 else 30
    cmd = [
        scrcpy_bin,
        "-s",
        serial,
        f"--display-id={did}",
        "--no-audio",
        f"--max-fps={fps}",
        f"--window-title=agb headless display {did} ({serial})",
    ]
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )
    meta["viewer_pid"] = proc.pid
    _headless_meta_path(serial).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {
        "action": "headless_show",
        "status": "showing",
        "serial": serial,
        "display_id": did,
        "pid": int(meta["pid"]),
        "viewer_pid": proc.pid,
        "show": True,
    }


def stop_headless(adb: AdbClient) -> dict[str, Any]:
    """Stop the hidden virtual display (and any PC preview window) and return agb to normal display 0."""
    serial = adb.resolve_serial()
    meta = load_headless_meta(serial)
    pid = int(meta.get("pid", 0) or 0) if meta else 0
    vpid = int(meta.get("viewer_pid", 0) or 0) if meta else 0
    did = int(meta.get("display_id", 0) or 0) if meta else 0
    if vpid > 0:
        _kill_pid(vpid)
    if pid > 0:
        _kill_pid(pid)
    if meta and meta.get("keep_awake"):
        adb.shell("svc power stayon false", check=False)
    p = _headless_meta_path(serial)
    if p.is_file():
        p.unlink(missing_ok=True)
    return {"action": "headless_stop", "serial": serial, "display_id": did, "status": "stopped"}


def headless_status(adb: AdbClient) -> dict[str, Any]:
    """Report whether hidden virtual display headless mode is active."""
    serial = adb.resolve_serial()
    meta = load_headless_meta(serial)
    if not meta:
        return {"action": "headless_status", "serial": serial, "active": False, "display_id": 0, "pid": None, "window": False}
    pid = int(meta.get("pid", 0) or 0)
    vpid = int(meta.get("viewer_pid", 0) or 0)
    did = int(meta.get("display_id", 0) or 0)
    alive = _pid_alive(pid) if pid > 0 else False
    viewer_alive = _pid_alive(vpid) if vpid > 0 else False
    has_window = bool(alive and (meta.get("show") or viewer_alive))
    return {
        "action": "headless_status",
        "serial": serial,
        "active": bool(alive and did > 0),
        "display_id": did if alive else 0,
        "pid": pid if alive else None,
        "viewer_pid": vpid if viewer_alive else None,
        "window": has_window,
        "size": meta.get("size"),
        "dpi": meta.get("dpi"),
    }
