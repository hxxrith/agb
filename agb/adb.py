"""Low-level ADB transport and device selection for agb."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Sequence


class AdbError(RuntimeError):
    """Raised when an ADB command fails or no target device is available."""

    def __init__(self, message: str, exit_code: int = 1, stderr: str = ""):
        super().__init__(message)
        self.exit_code = exit_code
        self.stderr = stderr


@dataclass(frozen=True)
class DeviceInfo:
    serial: str
    state: str
    product: str = ""
    model: str = ""
    device: str = ""
    transport_id: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "serial": self.serial,
            "state": self.state,
            "product": self.product,
            "model": self.model,
            "device": self.device,
            "transport_id": self.transport_id,
        }


def find_adb_binary() -> str:
    """Locate adb executable via AGB_ADB_PATH or PATH."""
    env_path = os.environ.get("AGB_ADB_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path
    found = shutil.which("adb")
    if found:
        return found
    raise AdbError(
        "adb not found on PATH. Install Android platform-tools/scrcpy or set AGB_ADB_PATH.",
        exit_code=2,
    )


def parse_devices_output(text: str) -> list[DeviceInfo]:
    """Parse `adb devices -l` output into DeviceInfo entries."""
    devices: list[DeviceInfo] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        kv: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                kv[k] = v
        devices.append(
            DeviceInfo(
                serial=serial,
                state=state,
                product=kv.get("product", ""),
                model=kv.get("model", ""),
                device=kv.get("device", ""),
                transport_id=kv.get("transport_id", ""),
            )
        )
    return devices


class AdbClient:
    """Wrapper around the adb CLI for a specific (or auto-selected) device."""

    def __init__(self, serial: str | None = None, adb_path: str | None = None):
        self.adb_path = adb_path or find_adb_binary()
        self._explicit_serial = serial or os.environ.get("AGB_SERIAL") or None
        self._resolved_serial: str | None = self._explicit_serial

    def _run(
        self,
        args: Sequence[str],
        *,
        timeout: float = 30.0,
        binary: bool = False,
        with_serial: bool = True,
    ) -> subprocess.CompletedProcess:
        cmd: list[str] = [self.adb_path]
        if with_serial:
            serial = self.resolve_serial()
            cmd.extend(["-s", serial])
        cmd.extend(args)
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout,
                text=not binary,
                encoding=None if binary else "utf-8",
                errors=None if binary else "replace",
            )
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb command timed out after {timeout}s: {' '.join(args)}") from exc
        except OSError as exc:
            raise AdbError(f"Failed to execute adb ({self.adb_path}): {exc}", exit_code=2) from exc

    def list_devices(self) -> list[DeviceInfo]:
        proc = self._run(["devices", "-l"], with_serial=False)
        if proc.returncode != 0:
            raise AdbError(proc.stderr.strip() or "adb devices failed", exit_code=2)
        return parse_devices_output(proc.stdout)

    def resolve_serial(self) -> str:
        if self._resolved_serial:
            return self._resolved_serial
        devices = [d for d in self.list_devices() if d.state == "device"]
        if not devices:
            raise AdbError(
                "No online Android devices found. Connect a device via USB/Wi-Fi and enable USB debugging.",
                exit_code=2,
            )
        if len(devices) > 1:
            listing = ", ".join(f"{d.serial} ({d.model or d.device})" for d in devices)
            raise AdbError(
                f"Multiple devices online ({listing}). Pass -s <serial> or set AGB_SERIAL.",
                exit_code=2,
            )
        self._resolved_serial = devices[0].serial
        return self._resolved_serial

    def shell(self, command: str, *, timeout: float = 30.0, check: bool = True) -> str:
        proc = self._run(["shell", command], timeout=timeout)
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise AdbError(f"adb shell failed (rc={proc.returncode}): {err}", stderr=err)
        return proc.stdout

    def shell_args(self, args: Sequence[str], *, timeout: float = 30.0, check: bool = True) -> str:
        proc = self._run(["shell", *args], timeout=timeout)
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise AdbError(f"adb shell failed (rc={proc.returncode}): {err}", stderr=err)
        return proc.stdout

    def exec_out(self, args: Sequence[str], *, timeout: float = 30.0) -> bytes:
        proc = self._run(["exec-out", *args], timeout=timeout, binary=True)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip() if proc.stderr else ""
            raise AdbError(f"adb exec-out failed (rc={proc.returncode}): {err}", stderr=err)
        return proc.stdout

    def raw(self, args: Sequence[str], *, timeout: float = 60.0) -> subprocess.CompletedProcess:
        use_serial = bool(self._explicit_serial)
        if not use_serial and args and args[0] not in {
            "devices",
            "start-server",
            "kill-server",
            "connect",
            "disconnect",
            "pair",
            "version",
            "help",
        }:
            try:
                self.resolve_serial()
                use_serial = True
            except AdbError:
                use_serial = False
        return self._run(args, timeout=timeout, with_serial=use_serial)

    def screen_size(self) -> tuple[int, int]:
        out = self.shell("wm size")
        override = re.search(r"Override size:\s*(\d+)x(\d+)", out)
        if override:
            return int(override.group(1)), int(override.group(2))
        physical = re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        if physical:
            return int(physical.group(1)), int(physical.group(2))
        raise AdbError(f"Unable to parse screen size from wm size output: {out.strip()}")
