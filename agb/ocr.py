"""indra-ocr visual inspection backend with automatic gridded-screenshot fallback."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError
from .annotate import capture_screenshot_bytes, save_screenshot
from .fast import ensure_fast_client
from .ui import UiElement, UiSnapshot, capture_snapshot, save_snapshot


def find_indra_ocr_binary() -> str | None:
    """Locate `indra-ocr` CLI executable via AGB_INDRA_OCR_PATH or PATH."""
    env_p = os.environ.get("AGB_INDRA_OCR_PATH")
    if env_p and os.path.isfile(env_p):
        return env_p
    return shutil.which("indra-ocr")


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
    """Parse `indra-ocr --format json` output into a clickable UiSnapshot with @eN refs."""
    # Find the JSON object line (indra-ocr outputs one JSON object per page)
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


def run_indra_ocr(
    adb: AdbClient,
    *,
    package: str = "",
    min_conf: float = 0.55,
    include_all: bool = False,
    max_elements: int = 200,
    timeout: float = 45.0,
) -> UiSnapshot:
    """Capture screen via fast daemon and run `indra-ocr --format json` to produce clickable @eN refs."""
    binary = find_indra_ocr_binary()
    if not binary:
        raise AdbError("indra-ocr binary not found on PATH (install with: pip install indra-ocr)")

    fc = ensure_fast_client(adb)
    serial = fc.serial or adb.resolve_serial()
    img_bytes = capture_screenshot_bytes(adb)

    tmp_path = Path(tempfile.gettempdir()) / f"agb-ocr-{int(time.time() * 1000)}.png"
    tmp_path.write_bytes(img_bytes)
    try:
        env = os.environ.copy()
        env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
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
        tmp_path.unlink(missing_ok=True)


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

    # Default visual inspector: indra-ocr (text + exact device-pixel bounding boxes as @eN refs)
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
            "fallback": None,
        }
    except AdbError as ocr_err:
        # Final fallback: gridded screenshot so vision agent can still see & tap exact device coords
        shot = save_screenshot(
            adb,
            grid=True,
            max_width=fallback_max_width,
        )
        return {
            "mode": "screenshot_fallback",
            "snapshot": snap,
            "ocr_error": str(ocr_err),
            "fallback": shot,
        }
