# AGENTS.md — Guide for AI Coding Agents Managing `agb`

This repository contains **`agb` (Agent Bridge)** — a fast `adb`-like shell CLI for AI agents to inspect and control Android devices and apps.

## Repository Layout

```text
agb/
  __init__.py    # Package version (__version__)
  __main__.py    # `python -m agb` entry point
  adb.py         # Low-level ADB transport, device discovery, raw passthrough
  fast.py        # Persistent on-device uiautomator2 JSON-RPC daemon over `adb forward`
  ui.py          # Semantic UI hierarchy parser, @eN ref cache, target resolution
  popup.py       # Safe promo banner, modal, dialog, and permission prompt dismissal
  ocr.py         # indra-ocr default visual inspection (warm worker -> CLI -> screenshot fallback)
  ocr_server.py  # Persistent local HTTP worker keeping OrtOCR warm in RAM on 127.0.0.1:19499
  wifi.py        # Wireless ADB debugging (USB-to-Wi-Fi tcpip, Android 11+ pair, connect/disconnect)
  annotate.py    # Screenshot capture + Pillow Set-of-Mark (@eN) bounding-box overlay
  actions.py     # High-level actions (tap, swipe, scroll, type, open, close, wait, run)
  mcp_server.py  # Zero-dependency stdio MCP (JSON-RPC 2.0) server exposing 12 typed tools
  cli.py         # Argument parser, --json output, command dispatch
tests/
  test_agb.py    # Unit tests (pytest, mocked FastClient/AdbClient — no phone required)
pyproject.toml   # Packaging metadata (uiautomator2>=3.0.0 core dep, Pillow optional)
README.md        # User documentation
```

## Core Architecture Rules

1. **Fast RPC mode is the default and only UI/input engine.**
   - All UI dumps, taps, long-presses, swipes, scrolls, keycodes, and screenshots go through `ensure_fast_client(adb)` in `agb/fast.py`.
   - Do **not** re-introduce slow `adb shell uiautomator dump` or `adb shell input tap/swipe` fallbacks.
   - `ensure_fast_client(adb)` auto-starts the on-device `u2.apk` JSON-RPC server (`com.github.uiautomator2.Console`) on first use and sets `waitForIdleTimeout = 100` so animated screens do not stall dumps.
2. **Never commit binaries or virtualenvs.**
   - Do **not** commit `u2.apk`, `.venv/`, `__pycache__/`, or `.pytest_cache/`.
   - `u2.apk` is loaded dynamically from the installed `uiautomator2` Python dependency (`find_u2_apk()`).
3. **High-precision popup handling only (`agb/popup.py`).**
   - Never guess raw screen coordinates to close a popup unless an explicit popup container (`popup_banner_image`, `interstitial`, `promo_dialog`, etc.) is verified in the UI tree.
   - OS runtime permission dialogs must stay **opt-in** (`--allow-permissions`).
4. **Agent-friendly CLI contract (`agb/cli.py`).**
   - Every command must support `--json` and `-s <serial>` before or after the subcommand (except after `adb`/`shell` passthrough).
   - Keep default text output compact and token-efficient: `parse_ui_xml` filters out `com.android.systemui` status bar and soft keyboard (IME) nodes by default when a foreground app is active (`--all` overrides).
   - Prefer single-process batching (`agb do "..." "..."` or `agb run -` or `agb scroll-until`) when chaining multiple steps to avoid per-call Python startup overhead.
   - Exit codes: `0` success, `1` action/not-found/timeout error, `2` usage/device error.
5. **Windows PowerShell compatibility.**
   - PowerShell treats `@e5` as splatting; `REF_RE` accepts both `@e5` and `e5`. Keep both supported.

## Development & Verification Workflow

### Run Unit Tests (Required Before Any Commit)
```bash
# Using project venv on Windows:
.venv\Scripts\python.exe -m pytest tests/test_agb.py -v

# Or generic Python/uv:
pytest tests/test_agb.py -v
```
Unit tests must mock `ensure_fast_client` so they pass offline without a connected Android device.

### Live Device Smoke Test (When an Android Device Is Attached)
```bash
agb devices
agb daemon status
agb state --json
agb snapshot --interactive --max 15
agb dismiss --dry-run
agb screenshot --annotate --max-width 480
```

### Adding a New Command
1. Implement the logic in `agb/actions.py` (or a dedicated module like `agb/popup.py`), returning a JSON-serializable `dict`.
2. Wire the subcommand and compact text + `--json` output in `agb/cli.py`.
3. If it belongs in multi-step macros, add it to `run_script()` in `agb/actions.py`.
4. Add unit tests in `tests/test_agb.py` (including edge cases / false-positive guards).
5. Update `README.md` (and installed `SKILL.md` if present on the machine).
6. Bump `__version__` in both `agb/__init__.py` and `pyproject.toml` for releases (and update `test_cli_version`).
