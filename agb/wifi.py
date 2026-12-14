"""Wireless ADB debugging helpers (USB-to-Wi-Fi tcpip, Android 11+ pairing, connect/disconnect)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError

DEFAULT_WIFI_PORT = 5555
IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
HOST_PORT_RE = re.compile(r"^([^:\s]+):(\d{1,5})$")


def _wifi_cache_path() -> Path:
    base = Path(os.environ.get("AGB_CACHE_DIR") or (Path.home() / ".agb" / "cache"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "wifi.json"


def _save_last_endpoint(endpoint: str, serial: str = "") -> None:
    p = _wifi_cache_path()
    data = {"last_endpoint": endpoint, "serial": serial, "updated_at": time.time()}
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_last_endpoint() -> str | None:
    p = _wifi_cache_path()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        ep = data.get("last_endpoint")
        return str(ep) if ep else None
    except (OSError, ValueError):
        return None


def parse_wlan_ip(text: str) -> str | None:
    """Extract a non-loopback IPv4 address from `ip route` or `ip addr show wlan0` output."""
    # Prefer `src <ip>` from `ip route`
    src_match = re.search(r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})\b", text)
    if src_match and not src_match.group(1).startswith("127."):
        return src_match.group(1)
    # Fallback: `inet <ip>/prefix` from `ip addr`
    inet_match = re.search(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/\d+", text)
    if inet_match and not inet_match.group(1).startswith("127."):
        return inet_match.group(1)
    # Last resort: first non-loopback IPv4
    for m in IPV4_RE.finditer(text):
        ip = m.group(1)
        if not ip.startswith("127.") and not ip.startswith("0."):
            return ip
    return None


def normalize_endpoint(target: str, *, default_port: int = DEFAULT_WIFI_PORT) -> str:
    """Ensure target has a port (defaults to :5555 when omitted)."""
    t = target.strip()
    if not t:
        raise AdbError("Missing host or host:port for wireless connect.", exit_code=2)
    m = HOST_PORT_RE.match(t)
    if m:
        port = int(m.group(2))
        if not 1 <= port <= 65535:
            raise AdbError(f"Invalid port {port} in {target!r}", exit_code=2)
        return f"{m.group(1)}:{port}"
    return f"{t}:{default_port}"


def get_device_wifi_ip(adb: AdbClient) -> str | None:
    """Query connected device's local Wi-Fi / hotspot IPv4 address (wlan0/ap0/swlan0)."""
    for iface in ("wlan0", "swlan0", "ap0"):
        out = adb.shell(f"ip -f inet addr show {iface} 2>/dev/null", check=False)
        ip = parse_wlan_ip(out)
        if ip:
            return ip
    out_route = adb.shell("ip route 2>/dev/null | grep -E 'wlan|ap0|swlan'", check=False)
    return parse_wlan_ip(out_route)


def wifi_enable(adb: AdbClient, *, port: int = DEFAULT_WIFI_PORT) -> dict[str, Any]:
    """Enable ADB over TCP/IP on a USB-connected device and connect wirelessly."""
    if not 1 <= port <= 65535:
        raise AdbError(f"Invalid port {port}. Must be 1-65535.", exit_code=2)

    serial = adb.resolve_serial()
    ip = get_device_wifi_ip(adb)
    if not ip:
        raise AdbError(
            "Could not detect device Wi-Fi IP (is Wi-Fi connected on the phone?).",
            exit_code=1,
        )

    proc = adb.raw(["tcpip", str(port)], timeout=15.0)
    if proc.returncode != 0:
        raise AdbError(f"adb tcpip {port} failed: {(proc.stderr or proc.stdout).strip()}")

    time.sleep(1.5)
    endpoint = f"{ip}:{port}"
    conn = adb._run(["connect", endpoint], with_serial=False, timeout=15.0)
    out = (conn.stdout or conn.stderr or "").strip()
    if conn.returncode != 0 or "unable to connect" in out.lower() or "failed" in out.lower():
        raise AdbError(f"adb connect {endpoint} failed: {out}")

    _save_last_endpoint(endpoint, serial=serial)
    return {
        "action": "wifi_enable",
        "serial": serial,
        "ip": ip,
        "port": port,
        "endpoint": endpoint,
        "output": out,
    }


def wifi_pair(adb: AdbClient, host_port: str, code: str) -> dict[str, Any]:
    """Pair with Android 11+ Wireless Debugging (`adb pair <ip:port> <code>`)."""
    ep = host_port.strip()
    if not HOST_PORT_RE.match(ep):
        raise AdbError("Pairing requires explicit <ip:port> from Android Wireless Debugging.", exit_code=2)
    c = code.strip()
    if not c:
        raise AdbError("Pairing code cannot be empty.", exit_code=2)

    proc = adb._run(["pair", ep, c], with_serial=False, timeout=20.0)
    out = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or "failed" in out.lower() or "error" in out.lower():
        raise AdbError(f"adb pair {ep} failed: {out}")

    return {"action": "wifi_pair", "endpoint": ep, "output": out}


def wifi_connect(adb: AdbClient, target: str | None = None) -> dict[str, Any]:
    """Connect to a wireless ADB device (or reconnect to last saved endpoint if target omitted)."""
    raw_target = target or load_last_endpoint()
    if not raw_target:
        raise AdbError(
            "No target specified and no previous wireless endpoint saved. Pass <ip[:port]>.",
            exit_code=2,
        )
    endpoint = normalize_endpoint(raw_target)
    proc = adb._run(["connect", endpoint], with_serial=False, timeout=15.0)
    out = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or "unable to connect" in out.lower() or "failed" in out.lower():
        raise AdbError(f"adb connect {endpoint} failed: {out}")

    _save_last_endpoint(endpoint)
    return {"action": "wifi_connect", "endpoint": endpoint, "output": out}


def wifi_disconnect(adb: AdbClient, target: str | None = None) -> dict[str, Any]:
    """Disconnect a wireless ADB endpoint (or all wireless endpoints if omitted)."""
    args = ["disconnect"]
    endpoint = ""
    if target:
        endpoint = normalize_endpoint(target)
        args.append(endpoint)
    proc = adb._run(args, with_serial=False, timeout=10.0)
    out = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0:
        raise AdbError(f"adb disconnect failed: {out}")
    return {"action": "wifi_disconnect", "endpoint": endpoint or "all", "output": out}


def wifi_status(adb: AdbClient) -> dict[str, Any]:
    """Report active wireless ADB devices, device wlan0 IP (if online), and last saved endpoint."""
    devs = adb.list_devices()
    wireless = [d.to_dict() for d in devs if ":" in d.serial]
    usb = [d.to_dict() for d in devs if ":" not in d.serial]
    device_ip: str | None = None
    if any(d.state == "device" for d in devs):
        try:
            device_ip = get_device_wifi_ip(adb)
        except AdbError:
            device_ip = None
    return {
        "action": "wifi_status",
        "device_ip": device_ip,
        "wireless_devices": wireless,
        "usb_devices": usb,
        "last_endpoint": load_last_endpoint(),
    }
