# Changelog

All notable changes to `agb` (Agent Bridge) are documented in this file.

## [0.10.0] - 2026-12-15
### Added
- Headless mode (`agb headless start|stop|status|displays`, alias `vd`) via hidden Android virtual display (`scrcpy --new-display --no-window`) and global `-d`/`--display`/`AGB_DISPLAY` routing across UI snapshots, taps, typing, scrolling, screenshots, and `agb_device` MCP tool.
- CAPTCHA/human-verification detection (`detect_captcha`) in `agb inspect` OCR results so agents immediately stop and notify the user instead of retrying or guessing.

### Fixed
- Auto-retry once (280 ms) in `capture_snapshot()` when Android returns a transient 0-element UI tree during transitions/tab switches.
- Route multi-character ASCII typing through `setText` / clipboard paste (`KEYCODE_PASTE`) before falling back to `adb shell input text` to prevent dropped characters.
- Allow `agb pause`, `agb delay`, `agb mcp`, and `agb do` (when steps don't invoke ADB) to run without requiring `adb` on `PATH` (fixes GitHub Actions CI `test_pause_command_in_do`).
- Migrated `pyproject.toml` license metadata to PEP 639 SPDX format (`license = "MIT"`, `license-files = ["LICENSE"]`).

## [0.9.0] - 2026-12-15
### Added
- Full Unicode & emoji support in `agb type` via `uiautomator2` RPC `setText` with automatic `setClipboard` + `KEYCODE_PASTE` fallback (plus RPC-backed `agb clipboard`).
- `agb doctor` one-command health check for `adb`, `u2.apk`, connected USB/Wi-Fi devices, on-device RPC daemon, warm `indra-ocr` worker, and Pillow.
- `agb logs` (`logcat`) filtered by app package PID (`--pkg`), log level (`--level`), substring (`--grep`), `--tail`, and `--clear`.
- Added `doctor` and `logs` support inside the `agb_device` MCP tool.

## [0.8.0] - 2026-12-15
### Added
- Built-in zero-dependency stdio MCP (Model Context Protocol) server (`agb mcp`, `agb/mcp_server.py`) exposing 12 compact typed tools (`agb_state`, `agb_inspect`, `agb_find`, `agb_tap`, `agb_type`, `agb_scroll`, `agb_key`, `agb_app`, `agb_dismiss`, `agb_wait`, `agb_screenshot`, `agb_device`) with native base64 PNG image responses.

## [0.7.0] - 2026-12-15
### Added
- Persistent local warm `indra-ocr` HTTP worker (`agb/ocr_server.py` on `127.0.0.1:19499`) with `HF_HUB_OFFLINE=1` cache reuse, `orient`/`order` bypass, 540px downscaling, and native device-pixel bounding-box rescaling (~4.5–6.8× faster `agb inspect`).
- `agb daemon status` and `agb daemon stop` now report and stop the local OCR worker alongside the on-device RPC server.

## [0.6.0] - 2026-12-14
### Added
- `indra-ocr` (`datalab-to/indra`) default visual inspection backend (`agb inspect` / `agb ocr` / `agb see`) for opaque WebViews and browsers with automatic `screenshot --grid` fallback.
- Optional `ocr` and `all` extras in `pyproject.toml`.

## [0.5.0] - 2026-12-14
### Added
- Opaque WebView/browser detection (`webview_opaque=true` in `agb snapshot`).
- Device-pixel coordinate grid overlay (`agb screenshot --grid [--grid-step 120]`).
- Automatic 1-retry on transient socket/HTTP disconnects in `FastClient._request`.
- `agb pause <seconds>` (`delay`) for waits inside `agb do`.

## [0.4.0] - 2026-12-14
### Added
- Wireless ADB debugging (`agb wifi` / `agb wireless`): `enable`, `pair`, `connect`, `disconnect`, `status`, with local `wlan0`/`swlan0`/`ap0` IP detection and last-endpoint caching.

## [0.3.0] - 2026-12-14
### Added
- Default read-only filtering of status bar (`com.android.systemui`) and soft keyboard (IME) nodes in `agb snapshot` (`--all` to include).
- `agb snapshot --tail` for chat/log screens.
- `agb type --hide-keyboard` and standalone `agb hide-keyboard`.
- `agb scroll-until <query>` single-process fast scroll loop.
- `agb do "<cmd1>" "<cmd2>" ...` single-process chaining and `agb run -` stdin JSON support.
- `AGENTS.md` maintenance guide for coding agents.

## [0.2.0] - 2026-12-14
### Changed
- Made persistent on-device `uiautomator2` JSON-RPC daemon the default and sole UI/input engine (auto-started on demand); removed slow ADB UI/input fallbacks.
### Added
- Safe popup, promo banner, modal, and opt-in OS permission dialog handling (`agb dismiss`, `agb open --dismiss`).

## [0.1.0] - 2026-12-14
### Added
- Initial release of `agb` (Agent Bridge) with semantic `@eN` UI snapshots, Set-of-Mark annotated screenshots, high-level app/input actions, `--json` output, and raw `adb` passthrough.
