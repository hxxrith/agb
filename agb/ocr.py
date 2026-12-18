"""indra-ocr visual inspection backend (warm persistent local worker + CLI + gridded-screenshot fallback)."""

from __future__ import annotations

import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError
from .annotate import capture_screenshot_bytes, save_screenshot
from .fast import ensure_fast_client
from .ocr_server import DEFAULT_OCR_PORT, LOOPBACK, MAX_BODY_BYTES, read_worker_token, worker_proof
from .ui import UiElement, UiSnapshot, capture_snapshot, save_snapshot


CAPTCHA_HINTS = (
    "slide to complete the puzzle",
    "verify you are human",
    "i'm not a robot",
    "security verification",
    "captcha",
    "press and hold",
)


def detect_captcha(snapshot: UiSnapshot | None) -> str | None:
    """Return matching human-verification/CAPTCHA prompt text if present, else None."""
    if snapshot is None:
        return None
    for e in snapshot.elements:
        hay = f"{e.text} {e.content_desc}".lower()
        for hint in CAPTCHA_HINTS:
            if hint in hay:
                return e.text or e.content_desc
    return None


def find_indra_ocr_binary() -> str | None:
    """Locate `indra-ocr` CLI executable via AGB_INDRA_OCR_PATH or PATH."""
    env_p = os.environ.get("AGB_INDRA_OCR_PATH")
    if env_p and os.path.isfile(env_p):
        return env_p
    return shutil.which("indra-ocr")


def find_indra_python() -> str | None:
    """Locate a Python interpreter that has `indra_ocr` installed."""
    env_py = os.environ.get("AGB_INDRA_PYTHON")
    if env_py and os.path.isfile(env_py):
        return env_py

    # 1. Check sibling Python of `indra-ocr` binary (e.g., Python313/Scripts/indra-ocr.exe -> Python313/python.exe)
    binary = find_indra_ocr_binary()
    if binary:
        bpath = Path(binary).resolve()
        for cand in (
            bpath.parent / "python.exe",
            bpath.parent / "python",
            bpath.parent.parent / "python.exe",
            bpath.parent.parent / "bin" / "python3",
            bpath.parent.parent / "bin" / "python",
        ):
            if cand.is_file():
                return str(cand)

    # 2. Check current Python if indra_ocr is importable here
    try:
        import indra_ocr  # noqa: F401

        return sys.executable
    except Exception:
        return None


def _ocr_port() -> int:
    return int(os.environ.get("AGB_OCR_PORT") or DEFAULT_OCR_PORT)


def _authenticate_worker(conn: http.client.HTTPConnection, token: str) -> bool:
    nonce = secrets.token_hex(16)
    conn.request(
        "GET",
        "/ping",
        headers={"X-AGB-Challenge": nonce, "X-AGB-Proof": worker_proof(token, nonce, role="client")},
    )
    resp = conn.getresponse()
    if resp.status != 200 or resp.will_close:
        return False
    raw = resp.read(1025)
    if len(raw) > 1024 or not resp.isclosed():
        return False
    reply = json.loads(raw)
    proof = reply.get("proof")
    return isinstance(proof, str) and hmac.compare_digest(
        proof.encode("utf-8"), worker_proof(token, nonce, role="worker").encode("ascii")
    )


def ping_ocr_server(port: int | None = None, *, timeout: float = 0.35) -> tuple[bool, float]:
    p = port or _ocr_port()
    t0 = time.perf_counter()
    token = read_worker_token(p)
    if token is None:
        return False, (time.perf_counter() - t0) * 1000.0
    conn = http.client.HTTPConnection(LOOPBACK, p, timeout=timeout)
    try:
        return _authenticate_worker(conn, token), (time.perf_counter() - t0) * 1000.0
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False, (time.perf_counter() - t0) * 1000.0
    finally:
        conn.close()


def stop_ocr_server(port: int | None = None) -> bool:
    p = port or _ocr_port()
    token = read_worker_token(p)
    if token is None:
        return False
    conn = http.client.HTTPConnection(LOOPBACK, p, timeout=1.0)
    try:
        if not _authenticate_worker(conn, token):
            return False
        conn.request("POST", "/shutdown", headers={"Authorization": f"Bearer {token}"})
        resp = conn.getresponse()
        return resp.status == 200
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def ensure_ocr_server(port: int | None = None, *, start_timeout: float = 20.0) -> int | None:
    """Ensure the persistent local indra-ocr HTTP worker is warm and return its port, or None."""
    p = port or _ocr_port()
    ok, _ = ping_ocr_server(p)
    if ok:
        return p

    py = find_indra_python()
    if not py:
        return None

    server_script = Path(__file__).resolve().parent / "ocr_server.py"
    env = os.environ.copy()
    env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )

    try:
        worker = subprocess.Popen(
            [py, str(server_script), "--port", str(p)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=creationflags,
            close_fds=(os.name != "nt"),
        )
    except OSError:
        return None

    deadline = time.monotonic() + start_timeout
    while time.monotonic() < deadline:
        ok, _ = ping_ocr_server(p, timeout=0.5)
        if ok:
            return p
        if worker.poll() is not None:
            return None
        time.sleep(0.25)
    return None


def parse_indra_json(
    raw_output: str,
    *,
    serial: str = "",
    package: str = "",
    min_conf: float = 0.55,
    include_status_bar: bool = False,
    max_elements: int = 200,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
) -> UiSnapshot:
    """Parse `indra-ocr --format json` (or warm server JSON) into a clickable UiSnapshot with @eN refs."""
    obj: dict[str, Any] | None = None
    for line in reversed(raw_output.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                candidate = json.loads(s)
                if isinstance(candidate, dict) and "lines" in candidate:
                    obj = candidate
                    break
            except ValueError:
                continue

    if obj is None:
        raise AdbError("indra-ocr did not return valid JSON with 'lines'")

    elements: list[UiElement] = []
    for item in obj.get("lines", []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        conf = float(item.get("conf", 0.0))
        box = item.get("box")
        if not text or conf < min_conf or not isinstance(box, list) or len(box) != 4:
            continue

        x1 = int(round(float(box[0]) * scale_x))
        y1 = int(round(float(box[1]) * scale_y))
        x2 = int(round(float(box[2]) * scale_x))
        y2 = int(round(float(box[3]) * scale_y))
        if x2 <= x1 or y2 <= y1:
            continue
        if not include_status_bar and y2 < 56:
            continue

        ref = f"@e{len(elements) + 1}"
        elements.append(
            UiElement(
                ref=ref,
                role="ocr",
                text=text,
                content_desc=f"conf={conf:.2f}",
                resource_id="",
                class_name="indra.ocr.Line",
                package=package,
                bounds=(x1, y1, x2, y2),
                clickable=True,
                enabled=True,
            )
        )
        if max_elements > 0 and len(elements) >= max_elements:
            break

    return UiSnapshot(
        serial=serial,
        timestamp=time.time(),
        package=package,
        elements=elements,
        webview_opaque=False,
    )


def _run_via_warm_server(
    img_bytes: bytes,
    *,
    serial: str,
    package: str,
    min_conf: float,
    include_all: bool,
    max_elements: int,
    max_width: int = 540,
    timeout: float = 25.0,
) -> UiSnapshot | None:
    if not img_bytes or len(img_bytes) > MAX_BODY_BYTES:
        return None
    port = ensure_ocr_server()
    if port is None:
        return None
    token = read_worker_token(port)
    if token is None:
        return None
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        if not _authenticate_worker(conn, token):
            return None
        conn.request(
            "POST",
            f"/ocr?max_width={int(max_width)}",
            body=img_bytes,
            headers={"Content-Type": "application/octet-stream", "Authorization": f"Bearer {token}"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        response_limit = 2 * 1024 * 1024
        raw = resp.read(response_limit + 1)
        if len(raw) > response_limit or not resp.isclosed():
            return None
        raw = raw.decode("utf-8", errors="replace")
        return parse_indra_json(
            raw,
            serial=serial,
            package=package,
            min_conf=min_conf,
            include_status_bar=include_all,
            max_elements=max_elements,
        )
    except Exception:
        return None
    finally:
        conn.close()


def run_indra_ocr(
    adb: AdbClient,
    *,
    package: str = "",
    min_conf: float = 0.55,
    include_all: bool = False,
    max_elements: int = 200,
    timeout: float = 45.0,
) -> UiSnapshot:
    """Capture screen via fast daemon and run indra-ocr (warm local server first, CLI fallback)."""
    fc = ensure_fast_client(adb)
    serial = fc.serial or adb.resolve_serial()
    img_bytes = capture_screenshot_bytes(adb)

    # 1. Fast path: persistent local warm indra-ocr worker (~1.5-2s, zero cold-start!)
    warm_snap = _run_via_warm_server(
        img_bytes,
        serial=serial,
        package=package,
        min_conf=min_conf,
        include_all=include_all,
        max_elements=max_elements,
    )
    if warm_snap is not None and warm_snap.elements:
        save_snapshot(warm_snap)
        return warm_snap

    # 2. Fallback: one-shot indra-ocr CLI subprocess
    binary = find_indra_ocr_binary()
    if not binary:
        raise AdbError("indra-ocr binary not found on PATH (install with: pip install indra-ocr)")

    suffix = ".jpg" if img_bytes.startswith(b"\xff\xd8") else ".png"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            tmp_path = Path(handle.name)
            handle.write(img_bytes)
        env = os.environ.copy()
        env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        env.setdefault("HF_HUB_OFFLINE", "1")
        proc = subprocess.run(
            [binary, str(tmp_path), "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise AdbError(f"indra-ocr failed (rc={proc.returncode}): {err[:300]}")

        snap = parse_indra_json(
            proc.stdout,
            serial=serial,
            package=package,
            min_conf=min_conf,
            include_status_bar=include_all,
            max_elements=max_elements,
        )
        if not snap.elements:
            raise AdbError("indra-ocr returned 0 readable text elements")
        save_snapshot(snap)
        return snap
    except subprocess.TimeoutExpired as exc:
        raise AdbError(f"indra-ocr timed out after {timeout}s") from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


_CAPTCHA_ACTIVITY_RE = re.compile(
    r"(captcha|verify|verification|antibot|anti_bot|challenge|arkose|turnstile|recaptcha)",
    re.I,
)


def detect_captcha_from_activity(adb: AdbClient) -> str | None:
    """Secondary CAPTCHA signal from focused Android window/activity name (helps when OCR misses cursive fonts)."""
    try:
        out = adb.shell(
            "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -n 4",
            timeout=4.0,
            check=False,
        )
    except AdbError:
        return None
    if not isinstance(out, str) or not out:
        return None
    m = _CAPTCHA_ACTIVITY_RE.search(out)
    return f"activity:{m.group(1)}" if m else None


def inspect_screen(
    adb: AdbClient,
    *,
    force_ocr: bool = False,
    interactive_only: bool = False,
    include_all: bool = False,
    max_elements: int = 200,
    tail: bool = False,
    min_conf: float = 0.55,
    fallback_max_width: int = 540,
) -> dict[str, Any]:
    """Inspect current screen: UI tree -> indra-ocr (default for opaque WebViews / --ocr) -> gridded screenshot fallback."""
    fc = ensure_fast_client(adb)
    snap: UiSnapshot | None = None

    if not force_ocr:
        try:
            snap = capture_snapshot(
                adb,
                interactive_only=interactive_only,
                include_all=include_all,
                max_elements=max_elements,
                tail=tail,
                save=True,
                fast=fc,
            )
            if not snap.webview_opaque and len(snap.elements) > 3:
                return {
                    "mode": "ui_tree",
                    "snapshot": snap,
                    "fallback": None,
                }
        except AdbError:
            snap = None

    # Default visual inspector: indra-ocr (warm worker -> CLI)
    pkg = snap.package if snap else ""
    try:
        ocr_snap = run_indra_ocr(
            adb,
            package=pkg,
            min_conf=min_conf,
            include_all=include_all,
            max_elements=max_elements,
        )
        return {
            "mode": "indra_ocr",
            "snapshot": ocr_snap,
            "captcha": detect_captcha(ocr_snap) or detect_captcha_from_activity(adb),
            "fallback": None,
        }
    except AdbError as ocr_err:
        # Final fallback: gridded screenshot so vision agent can still see & tap exact device coords
        shot = save_screenshot(
            adb,
            grid=True,
            max_width=fallback_max_width,
        )
        cap = detect_captcha_from_activity(adb)
        return {
            "mode": "screenshot_fallback",
            "snapshot": snap,
            "captcha": cap,
            "ocr_error": str(ocr_err),
            "fallback": shot,
        }
