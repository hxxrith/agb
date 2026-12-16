"""Persistent on-device uiautomator2 JSON-RPC daemon backend for 10x faster agb operations."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError

DEFAULT_DEVICE_PORT = 9008
DEFAULT_LOCAL_PORT_BASE = 19008
DEFAULT_ADB_HOST = "127.0.0.1"
DEFAULT_ADB_PORT = 5037
REMOTE_U2_PATH = "/data/local/tmp/u2.apk"
REMOTE_U2_LOG = "/data/local/tmp/agb_u2.log"


def _adb_server_addr() -> tuple[str, int]:
    host = os.environ.get("ANDROID_ADB_SERVER_HOST") or DEFAULT_ADB_HOST
    try:
        port = int(os.environ.get("ANDROID_ADB_SERVER_PORT") or DEFAULT_ADB_PORT)
    except ValueError:
        port = DEFAULT_ADB_PORT
    return host, port


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("ADB server closed connection unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def _adb_send_command(sock: socket.socket, cmd: str) -> None:
    raw = cmd.encode("utf-8")
    sock.sendall(f"{len(raw):04x}".encode("ascii") + raw)
    status = _recv_exact(sock, 4)
    if status == b"OKAY":
        return
    if status == b"FAIL":
        length = int(_recv_exact(sock, 4).decode("ascii"), 16)
        msg = _recv_exact(sock, length).decode("utf-8", errors="replace")
        raise AdbError(f"ADB tunnel failed ({cmd}): {msg}")
    raise AdbError(f"Unexpected ADB server response ({cmd}): {status!r}")


class _AdbTunneledHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection tunneled directly over the ADB server socket (zero localhost TCP forward ports)."""

    def __init__(
        self,
        serial: str,
        device_port: int = DEFAULT_DEVICE_PORT,
        *,
        timeout: float = 10.0,
        adb_host: str | None = None,
        adb_port: int | None = None,
    ):
        super().__init__("127.0.0.1", device_port, timeout=timeout)
        default_host, default_port = _adb_server_addr()
        self._serial = serial
        self._device_port = int(device_port)
        self._adb_host = adb_host or default_host
        self._adb_port = int(adb_port or default_port)

    def connect(self) -> None:
        sock = socket.create_connection((self._adb_host, self._adb_port), timeout=self.timeout)
        try:
            sock.settimeout(self.timeout)
            target = f"host:transport:{self._serial}" if self._serial else "host:transport-any"
            _adb_send_command(sock, target)
            _adb_send_command(sock, f"tcp:{self._device_port}")
        except Exception:
            sock.close()
            raise
        self.sock = sock


def _cache_dir() -> Path:
    base = Path(os.environ.get("AGB_CACHE_DIR") or (Path.home() / ".agb" / "cache"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _daemon_meta_path(serial: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", serial)
    return _cache_dir() / f"{safe}.daemon.json"


def _default_local_port(serial: str) -> int:
    # Deterministic port in 19008..19999 per device serial
    h = int(hashlib.sha1(serial.encode("utf-8")).hexdigest()[:4], 16)
    return DEFAULT_LOCAL_PORT_BASE + (h % 900)


def find_u2_apk() -> Path:
    """Locate bundled u2.apk from AGB_U2_APK or installed uiautomator2 package."""
    env_p = os.environ.get("AGB_U2_APK")
    if env_p and Path(env_p).is_file():
        return Path(env_p)
    try:
        import uiautomator2  # type: ignore

        p = Path(uiautomator2.__file__).parent / "assets" / "u2.apk"
        if p.is_file():
            return p
    except Exception:
        pass
    # Also check sibling .venv next to agb package
    pkg_root = Path(__file__).resolve().parent.parent
    candidate = pkg_root / ".venv" / "Lib" / "site-packages" / "uiautomator2" / "assets" / "u2.apk"
    if candidate.is_file():
        return candidate
    raise AdbError(
        "u2.apk not found. Install uiautomator2 (`uv pip install uiautomator2`) or set AGB_U2_APK.",
        exit_code=2,
    )


class FastClient:
    """Zero-subprocess HTTP JSON-RPC client talking to on-device u2.apk via direct ADB socket."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = DEFAULT_LOCAL_PORT_BASE,
        serial: str = "",
        *,
        device_port: int = DEFAULT_DEVICE_PORT,
        transport: str = "adb",
        adb_host: str | None = None,
        adb_port: int | None = None,
    ):
        self.host = host
        self.port = port
        self.serial = serial
        self.device_port = int(device_port)
        self.transport = transport
        self.adb_host = adb_host
        self.adb_port = adb_port

    def _open_connection(self, timeout: float) -> http.client.HTTPConnection:
        if self.transport == "adb":
            return _AdbTunneledHTTPConnection(
                serial=self.serial,
                device_port=self.device_port,
                timeout=timeout,
                adb_host=self.adb_host,
                adb_port=self.adb_port,
            )
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _endpoint_label(self) -> str:
        if self.transport == "adb":
            return f"adb://{self.serial or 'default'}:tcp:{self.device_port}"
        return f"{self.host}:{self.port}"

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float = 10.0
    ) -> bytes:
        headers = {
            "User-Agent": "agb-fast",
            "Accept-Encoding": "",
            "Content-Type": "application/json",
        }
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        last_exc: Exception | None = None
        endpoint = self._endpoint_label()
        for attempt in range(2):
            conn = self._open_connection(timeout=timeout)
            try:
                conn.request(method, path, body=payload, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                if resp.status != 200:
                    raise AdbError(f"Fast daemon HTTP {resp.status}: {data.decode('utf-8', 'replace')[:200]}")
                return data
            except AdbError:
                raise
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, EOFError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.12)
                    continue
                raise AdbError(f"Fast daemon unreachable on {endpoint}: {exc}") from exc
            except Exception as exc:
                raise AdbError(f"Fast daemon unreachable on {endpoint}: {exc}") from exc
            finally:
                conn.close()
        raise AdbError(f"Fast daemon unreachable on {endpoint}: {last_exc}")

    def ping(self, *, timeout: float = 1.0) -> tuple[bool, float]:
        t0 = time.perf_counter()
        try:
            raw = self._request("GET", "/ping", timeout=timeout)
            ok = b"pong" in raw.lower()
            return ok, (time.perf_counter() - t0) * 1000.0
        except AdbError:
            return False, (time.perf_counter() - t0) * 1000.0

    def rpc(self, method: str, params: Any = None, *, timeout: float = 10.0) -> Any:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": [] if params is None else params,
        }
        raw = self._request("POST", "/jsonrpc/0", body=body, timeout=timeout)
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise AdbError(f"Invalid JSON-RPC response from fast daemon: {exc}") from exc
        if "error" in data and data["error"]:
            msg = data["error"].get("message", str(data["error"]))
            raise AdbError(f"Fast daemon RPC error ({method}): {msg}")
        return data.get("result")

    def device_info(self) -> dict[str, Any]:
        res = self.rpc("deviceInfo", [], timeout=3.0)
        return res if isinstance(res, dict) else {}

    def dump_hierarchy(
        self, *, compressed: bool = False, max_depth: int = 50, display_id: int | None = None
    ) -> str:
        res = self.rpc("dumpWindowHierarchy", [compressed, int(max_depth)], timeout=12.0)
        if not isinstance(res, str) or "<hierarchy" not in res:
            raise AdbError("Fast daemon dumpWindowHierarchy returned empty/invalid XML")
        if display_id is not None and display_id > 0:
            try:
                import xml.etree.ElementTree as ET

                xml_start = res.find("<?xml")
                if xml_start == -1:
                    xml_start = res.find("<hierarchy")
                root = ET.fromstring(res[xml_start:].strip())
                target = str(int(display_id))
                matching = [
                    child for child in list(root)
                    if child.attrib.get("display-id") == target
                ]
                if matching:
                    for child in list(root):
                        if child not in matching:
                            root.remove(child)
                    return ET.tostring(root, encoding="unicode")
            except Exception:
                pass
        return res

    def click(self, x: int, y: int) -> bool:
        return bool(self.rpc("click", [int(x), int(y)], timeout=5.0))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration_ms: int = 300) -> bool:
        # uiautomator2 swipe uses steps (~5ms per step)
        steps = max(4, min(200, int(duration_ms / 5)))
        return bool(self.rpc("swipe", [int(x1), int(y1), int(x2), int(y2), steps], timeout=8.0))

    def press_key_code(self, code: int) -> bool:
        return bool(self.rpc("pressKeyCode", [int(code)], timeout=5.0))

    def set_text(self, text: str, selector: dict[str, Any] | None = None) -> bool:
        sel = selector or {"focused": True}
        return bool(self.rpc("setText", [sel, text], timeout=6.0))

    def clear_text(self, selector: dict[str, Any] | None = None) -> bool:
        sel = selector or {"focused": True}
        return bool(self.rpc("clearTextField", [sel], timeout=6.0))

    def get_clipboard(self) -> str:
        res = self.rpc("getClipboard", [], timeout=4.0)
        return "" if res is None else str(res)

    def set_clipboard(self, text: str, label: str = "agb") -> bool:
        res = self.rpc("setClipboard", [label, text], timeout=4.0)
        # u2.apk `setClipboard` is a void method (returns JSON-RPC null/None on success)
        return res is None or bool(res)

    def screenshot_bytes(self) -> bytes:
        res = self.rpc("takeScreenshot", [1, 100], timeout=10.0)
        if isinstance(res, str) and res:
            return base64.b64decode(res)
        raise AdbError("Fast daemon takeScreenshot returned empty result")


def load_daemon_meta(serial: str | None = None) -> dict[str, Any] | None:
    """Load saved daemon metadata for a serial (or the single active daemon if serial omitted)."""
    if isinstance(serial, str) and serial:
        p = _daemon_meta_path(serial)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    # No explicit serial: if exactly one daemon file exists, use it without even calling adb!
    files = list(_cache_dir().glob("*.daemon.json"))
    if len(files) == 1:
        try:
            return json.loads(files[0].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return None


def get_fast_client(serial: str | None = None) -> FastClient | None:
    """Return a live FastClient if the persistent daemon is already running, else None."""
    meta = load_daemon_meta(serial)
    if not meta:
        return None
    meta_serial = str(meta.get("serial", ""))
    if not meta_serial:
        return None
    device_port = int(meta.get("device_port") or DEFAULT_DEVICE_PORT)
    client = FastClient(serial=meta_serial, device_port=device_port, transport="adb")
    ok, _ = client.ping(timeout=0.5)
    return client if ok else None


def ensure_fast_client(adb: AdbClient) -> FastClient:
    """Return a live FastClient, auto-starting the persistent on-device daemon if needed."""
    fc = get_fast_client(adb._explicit_serial)
    if fc is not None:
        return fc
    res = start_daemon(adb)
    return FastClient(
        serial=str(res["serial"]),
        device_port=int(res["device_port"]),
        transport="adb",
    )


def _cleanup_legacy_tcp_forwards(adb: AdbClient, serial: str, meta: dict[str, Any] | None = None) -> None:
    """Remove any leftover legacy adb forward tcp:PORT rules so no unauthenticated localhost port stays open."""
    ports = {_default_local_port(serial)}
    if meta and meta.get("local_port"):
        try:
            ports.add(int(meta["local_port"]))
        except (TypeError, ValueError):
            pass
    for p in ports:
        if p > 0:
            try:
                adb.raw(["forward", "--remove", f"tcp:{p}"], timeout=5.0)
            except Exception:
                pass


def start_daemon(
    adb: AdbClient,
    *,
    local_port: int | None = None,
    device_port: int = DEFAULT_DEVICE_PORT,
    restart: bool = False,
) -> dict[str, Any]:
    """Push u2.apk if needed and start persistent on-device RPC server (tunneled directly over ADB, 0 TCP ports)."""
    del local_port  # No longer binds a localhost TCP forward port
    serial = adb.resolve_serial()
    old_meta = load_daemon_meta(serial)
    _cleanup_legacy_tcp_forwards(adb, serial, old_meta)

    client = FastClient(serial=serial, device_port=device_port, transport="adb")

    if not restart:
        ok, ms = client.ping(timeout=0.5)
        if ok:
            _save_daemon_meta(serial, device_port)
            return {
                "serial": serial,
                "transport": "adb",
                "local_port": None,
                "device_port": device_port,
                "status": "already_running",
                "ping_ms": round(ms, 2),
            }

    if restart:
        stop_daemon(adb)

    apk_path = find_u2_apk()
    local_size = apk_path.stat().st_size

    # Push u2.apk only if missing or size differs
    remote_stat = adb.shell(f"ls -l {REMOTE_U2_PATH} 2>/dev/null || true", check=False)
    if str(local_size) not in remote_stat:
        proc = adb.raw(["push", str(apk_path), REMOTE_U2_PATH], timeout=30.0)
        if proc.returncode != 0:
            raise AdbError(f"Failed to push u2.apk: {proc.stderr or proc.stdout}")

    # Kill any stale u2 server on the same port and launch detached on-device
    adb.shell("pkill -f com.github.uiautomator2.Console 2>/dev/null || true", check=False)
    launch_cmd = (
        f"nohup sh -c \"CLASSPATH='{REMOTE_U2_PATH}' app_process / "
        f"com.github.uiautomator2.Console -p {device_port}\" "
        f">{REMOTE_U2_LOG} 2>&1 </dev/null &"
    )
    adb.shell(launch_cmd, check=False)

    # Wait for /ping -> pong directly over ADB socket (no adb forward port opened)
    startup_timeout = 14.0 if ":" in serial else 8.0
    deadline = time.monotonic() + startup_timeout
    ping_ms = 0.0
    while time.monotonic() < deadline:
        ok, ping_ms = client.ping(timeout=0.6)
        if ok:
            # Lower waitForIdleTimeout so animated apps (e.g., carousels) don't stall dumps
            try:
                cfg = client.rpc("getConfigurator", [], timeout=2.0)
                if isinstance(cfg, dict):
                    cfg["waitForIdleTimeout"] = 100
                    client.rpc("setConfigurator", [cfg], timeout=2.0)
            except Exception:
                pass
            _save_daemon_meta(serial, device_port)
            return {
                "serial": serial,
                "transport": "adb",
                "local_port": None,
                "device_port": device_port,
                "status": "started",
                "ping_ms": round(ping_ms, 2),
            }
        time.sleep(0.25)

    log_tail = adb.shell(f"tail -n 20 {REMOTE_U2_LOG} 2>/dev/null || true", check=False).strip()
    raise AdbError(f"Fast daemon failed to start within {startup_timeout:.0f}s. Device log:\n{log_tail}")


def _save_daemon_meta(serial: str, device_port: int, local_port: int | None = None) -> None:
    p = _daemon_meta_path(serial)
    data = {
        "serial": serial,
        "transport": "adb",
        "local_port": local_port,
        "device_port": device_port,
        "started_at": time.time(),
    }
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def stop_daemon(adb: AdbClient) -> dict[str, Any]:
    """Stop the on-device u2 server and remove any legacy port forwarding & metadata."""
    serial = adb.resolve_serial()
    meta = load_daemon_meta(serial)
    adb.shell("pkill -f com.github.uiautomator2.Console 2>/dev/null || true", check=False)
    _cleanup_legacy_tcp_forwards(adb, serial, meta)
    p = _daemon_meta_path(serial)
    if p.is_file():
        p.unlink(missing_ok=True)
    return {"serial": serial, "status": "stopped"}


def daemon_status(adb: AdbClient) -> dict[str, Any]:
    """Check daemon status and ping latency over direct ADB socket."""
    serial = adb.resolve_serial()
    meta = load_daemon_meta(serial)
    if not meta:
        return {"serial": serial, "running": False, "transport": "adb", "local_port": None, "ping_ms": None}
    device_port = int(meta.get("device_port") or DEFAULT_DEVICE_PORT)
    client = FastClient(serial=serial, device_port=device_port, transport="adb")
    ok, ms = client.ping(timeout=1.0)
    return {
        "serial": serial,
        "running": ok,
        "transport": "adb",
        "local_port": None,
        "device_port": device_port,
        "ping_ms": round(ms, 2) if ok else None,
    }
