<div align="center">

[![CI](https://github.com/hxxrith/agb/actions/workflows/ci.yml/badge.svg)](https://github.com/hxxrith/agb/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version: 0.9.0](https://img.shields.io/badge/Version-0.9.0-green.svg)](https://github.com/hxxrith/agb/releases)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Platform: Android](https://img.shields.io/badge/Platform-Android%20(ADB)-brightgreen.svg)](https://developer.android.com/tools/adb)

<h1 align="center">agb — Agent Bridge v0.9.0</h1>

<h4 align="center"><b>
A fast, adb-like shell CLI purpose-built for AI coding agents to inspect and control Android apps.
</b></h4>

</div>

---

**`agb` (Agent Bridge)** turns Android UI automation into compact, token-efficient shell commands. Instead of slow `adb shell uiautomator dump` round-trips, `agb` auto-starts a persistent on-device `uiautomator2` JSON-RPC daemon over `adb forward` — giving AI agents **~115–255 ms UI snapshots**, **~165 ms taps**, semantic **`@e1`/`@e2` element refs**, **Set-of-Mark annotated screenshots**, **safe popup dismissal**, and **single-process command chaining** with zero APK install prompts.

> **Note:** Intended for authorized device automation, app testing, and personal agentic workflows on your own Android devices or emulators.

---

## Changelogs

### Changelog v0.9.0
```text
Added Unicode & Emoji support for `agb type` via uiautomator2 RPC `setText` with automatic `setClipboard` + paste fallback (also upgraded `agb clipboard` to use fast RPC first)
Added `agb doctor` one-command health check (adb, u2.apk, USB/Wi-Fi devices, fast RPC daemon, warm indra-ocr worker, Pillow)
Added `agb logs` (`logcat`) filtered by app PID (`--pkg`), level (`--level W|E|I`), substring (`--grep`), `--tail`, and `--clear`
Exposed `doctor` and filtered `logs` inside `agb_device` MCP tool
Expanded pytest suite to 34 offline unit tests
```

### Changelog v0.8.0
```text
Added built-in zero-dependency stdio MCP server (`agb mcp`, `agb/mcp_server.py`):
  - Exposes 12 compact typed MCP tools (agb_state, agb_inspect, agb_find, agb_tap, agb_type, agb_scroll, agb_key, agb_app, agb_dismiss, agb_wait, agb_screenshot, agb_device)
  - Stays warm in memory for zero per-call Python startup overhead and zero shell-quoting issues
  - Returns native MCP base64 PNG image blocks for screenshots and OCR fallback
Expanded pytest suite to 31 offline unit tests
```

### Changelog v0.7.0
```text
Added persistent local warm `indra-ocr` HTTP worker (`agb/ocr_server.py`, auto-started on 127.0.0.1:19499):
  - Keeps `OrtOCR` (det.onnx + rec.onnx) warm in RAM with `HF_HUB_OFFLINE=1` (zero cold-start / network checks)
  - Skips unnecessary PDF scan orientation/order passes (`orient=None`, `order=None`) and downscales to 540px before OCR while rescaling bounding boxes back to exact native device pixels
  - Drops `agb inspect` OCR latency from ~17s down to ~2–3s (~6–8x faster)
  - `agb daemon status` / `agb daemon stop` now also report and stop the local OCR worker
Expanded pytest suite to 28 offline unit tests
```

### Changelog v0.6.0
```text
Added `indra-ocr` (datalab-to/indra) as the default visual inspection backend (`agb inspect` / `agb ocr` / `agb see`):
  - Native Android screens use the fast semantic UI tree (`mode=ui_tree`)
  - Opaque WebViews / browsers (or `--ocr`) automatically run `indra-ocr` to produce clickable `@eN` text refs with exact device-pixel bounds (`mode=indra_ocr`)
  - If `indra-ocr` is unavailable or fails, automatically falls back to a device-pixel gridded screenshot (`mode=screenshot_fallback`)
Added `ocr` and `all` optional extras in pyproject.toml
Expanded pytest suite to 27 offline unit tests
```

### Changelog v0.5.0
```text
Added opaque WebView/browser detection (`webview_opaque=true` hint in `agb snapshot` header & JSON)
Added `agb screenshot --grid [--grid-step 120]` device-pixel coordinate grid overlay (labels always match real `agb tap x,y` coordinates even when downscaled with `--max-width`)
Added automatic 1-retry on transient HTTP/socket disconnects in `FastClient._request` for rock-solid wireless ADB
Added `agb pause <seconds>` (alias `delay`) for clean waits inside `agb do` without conflicting with `agb sleep` (lock key)
Expanded pytest suite to 24 offline unit tests
```

### Changelog v0.4.0
```text
Added Wireless ADB Debugging (`agb wifi` / `agb wireless`):
  - `agb wifi enable [--port 5555]` (auto-detects USB device Wi-Fi IP, enables tcpip, connects wirelessly)
  - `agb wifi pair <ip:port> <code>` (Android 11+ Wireless Debugging pairing)
  - `agb wifi connect [ip[:port]]` (connects or reconnects to last saved wireless endpoint)
  - `agb wifi disconnect [ip:port]` (disconnects one or all wireless devices)
  - `agb wifi status` (shows device wlan0 IP and active wireless/USB connections)
Expanded pytest suite to 21 offline unit tests
```

### Changelog v0.3.0
```text
Added default read-only filtering of status bar (com.android.systemui) and soft keyboard (IME) noise in `agb snapshot` (--all to include)
Added `agb snapshot --tail` to keep the last N elements while preserving real @eN refs (ideal for chats & logs)
Added `agb type --hide-keyboard` and standalone `agb hide-keyboard` (checks mInputShown before dismissing)
Added `agb scroll-until <query>` single-process fast scroll loop
Added `agb do "<cmd1>" "<cmd2>" ...` single-process chaining and `agb run -` stdin JSON support
Added AGENTS.md guide for coding agents managing the repo
Expanded pytest suite to 19 offline unit tests
```

### Changelog v0.2.0
```text
Made persistent on-device uiautomator2 JSON-RPC daemon the default and sole UI/input engine (auto-started on demand)
Removed slow ADB uiautomator/input/screencap fallbacks and --no-fast toggle
Added safe popup, modal, promo banner, and opt-in permission handling (`agb dismiss`, `agb open --dismiss`)
Added `uiautomator2>=3.0.0` as core dependency (no binary u2.apk committed to Git)
Added .gitignore for clean packaging
```

### Changelog v0.1.0
```text
Initial release of agb (Agent Bridge)
Semantic UI tree snapshots with per-device @eN ref cache
Set-of-Mark annotated screenshots (--annotate, --max-width)
High-level actions: tap, longpress, type, swipe, scroll, key, open, close, wait, notifications, clipboard, run
Universal --json output, multi-device -s/--serial support, and raw `agb adb` / `agb shell` passthrough
```

---

## Prerequisites

1. **Python 3.10+** and **`adb`** available on `PATH` (or set `AGB_ADB_PATH`).
2. **USB Debugging** enabled on your Android device:

```text
1. Open Settings on your Android device
2. Go to About phone / About device
3. Tap Build Number 7 times to unlock Developer options
4. Go to System -> Developer options
5. Enable USB Debugging (and USB Debugging (Security settings) if prompted)
6. Connect via USB (or Wireless ADB) and tap Allow on the authorization prompt
```

Verify your device is visible:
```console
$ adb devices -l
```

---

## Installation

Pull the latest release and install in an isolated virtual environment (recommended):

```console
$ git clone https://github.com/hxxrith/agb.git
$ cd agb
$ uv venv .venv
$ uv pip install --python .venv/Scripts/python.exe -e ".[vision]"
```

Or with standard `pip`:

```console
$ git clone https://github.com/hxxrith/agb.git
$ cd agb
$ pip install -e ".[vision]"
```

> **Optional `[vision]` extra:** Installs `Pillow` for `agb screenshot --annotate` (Set-of-Mark `@eN` bounding boxes) and `--max-width` downscaling.

---

## Usage

### Quick Start (Observe → Act → Verify)

```console
$ agb devices
$ agb state
$ agb open shopee --dismiss
$ agb snapshot --interactive
$ agb tap e5
$ agb type "hello world" -t e3 --enter --hide-keyboard
$ agb screenshot --annotate --max-width 720
```

> **Windows PowerShell tip:** PowerShell treats `@e5` as splatting. Pass `e5` (without `@`) or quote it as `'@e5'`.

---

### Command Reference

Global flags (`-s <serial>` / `AGB_SERIAL`, `--json`) can appear before or after any subcommand (except after `adb` / `shell` passthrough).

| Category | Command | Description |
|---|---|---|
| **Observe** | `agb devices` | List connected Android devices |
| | `agb state` | Compact device state (foreground app, resolution, display/wake, battery, keyboard) |
| | `agb current` | Current foreground `package/activity` |
| | `agb snapshot` (`snap`) | Semantic UI tree with `@e1`, `@e2`, ... refs (filters status bar & keyboard by default; flags: `-i`, `-a`, `--max N`, `--tail`, `--compressed`) |
| | `agb inspect` (`ocr`, `see`) | Smart screen inspection: UI tree → **`indra-ocr`** default visual OCR (`@eN` clickable refs) → gridded screenshot fallback (`--ocr` forces OCR, `--min-conf 0.55`) |
| | `agb find <query>` | Search UI tree by text, `id:<res>`, `desc:<str>`, `role:<r>`, or `class:<c>` (`--cached` skips re-dump) |
| | `agb screenshot` (`shot`) | Capture PNG (`--annotate` for `@eN` Set-of-Mark boxes, `--grid` for device-pixel tap grid, `--max-width N`, `-o path`) |
| | `agb notifications` (`notifs`) | List active notifications (`--limit N`) |
| | `agb clipboard [text]` (`clip`) | Read or write device clipboard (via fast RPC with `cmd clipboard` fallback) |
| | `agb logs` (`logcat`) | Filtered Android logcat (`--pkg <pkg>`, `--level W\|E\|I`, `--grep <str>`, `--tail 40`, `--clear`) |
| | `agb doctor` | One-command health check (`adb`, `u2.apk`, device, RPC daemon, `indra-ocr`, Pillow) |
| **Interact** | `agb tap <target>` | Tap `@eN` / `eN`, `"Text"`, `id:<res>`, or `x,y` (`--fresh`, `--index N`) |
| | `agb longpress <target>` | Long-press target (`--ms 800`) |
| | `agb type <text>` | Type text including Unicode & emoji (`-t <target>`, `--clear`, `--enter`, `--hide-keyboard`, `--fresh`) |
| | `agb hide-keyboard` | Dismiss soft keyboard only if currently visible |
| | `agb swipe <spec>` | Raw finger swipe (`up\|down\|left\|right` or `x1,y1,x2,y2`, `--ms`, `--distance`) |
| | `agb scroll <dir>` | Viewport scroll (`down\|up\|left\|right`; `scroll down` drags finger up) |
| | `agb scroll-until <query>` | Fast single-process scroll loop until element appears (`--dir`, `--max`, `--distance`, `--ms`, `--delay`) |
| | `agb key <name\|code>` | Send semantic key (`back`, `home`, `recents`, `enter`, `del`, `tab`, `power`, `volup`, `voldown`, `wake`, `sleep`, ...) or keycode |
| | `agb back \| home \| recents \| wake \| sleep` | Direct key shortcuts |
| **Apps & Popups** | `agb apps` | List installed packages (`-3` user-only, `-f <filter>`) |
| | `agb open <target>` | Launch app by package, fuzzy name, `pkg/activity`, or URL (`--dismiss`, `--allow-permissions`) |
| | `agb close <pkg>` | Force-stop an app package |
| | `agb dismiss` (`popup`, `unblock`) | Safely detect & clear promo banners, modals, dialogs (`--max 3`, `--dry-run`, `--allow-permissions`) |
| **Sync & Chaining** | `agb wait <query>` | Poll UI tree until element appears (or disappears with `--gone`, `--timeout`, `--interval`) |
| | `agb do "<cmd1>" "<cmd2>" ...` | Chain multiple `agb` commands in a single process (zero Python startup tax) |
| | `agb pause <sec>` (`delay`) | Wait N seconds (for use inside `agb do`; distinct from `agb sleep` lock key) |
| | `agb run <steps.json\|->` | Execute a JSON array of steps from file or stdin (`-`) |
| **Daemon** | `agb daemon start\|stop\|restart\|status` | Manage persistent on-device `uiautomator2` JSON-RPC daemon and local `indra-ocr` worker |
| **MCP** | `agb mcp` | Run built-in zero-dependency stdio MCP server (12 typed tools for AI clients) |
| **Wireless** | `agb wifi enable [--port 5555]` | Switch USB device to Wi-Fi ADB (`tcpip`) and connect automatically |
| | `agb wifi pair <ip:port> <code>` | Pair with Android 11+ Wireless Debugging |
| | `agb wifi connect [ip[:port]]` | Connect wirelessly (or reconnect to last saved IP if omitted) |
| | `agb wifi disconnect [ip:port]` | Disconnect wireless device (or all if omitted) |
| | `agb wifi status` | Show device Wi-Fi IP and active wireless/USB connections |
| **Passthrough** | `agb shell <cmd...>` | Run raw `adb shell` command |
| | `agb adb <args...>` | Raw passthrough to underlying `adb` |

---

### Single-Process Chaining & Macros

Chain multiple commands without paying Python startup on each step:

```console
$ agb do "open whatsapp" "tap e21" "type hi -t id:entry --hide-keyboard" "tap id:send" "snapshot --tail --max 8"
```

Or pipe a JSON macro via `agb run -`:

```json
[
  {"action": "open", "target": "settings"},
  {"action": "dismiss"},
  {"action": "scroll_until", "query": "Battery", "max": 8},
  {"action": "tap", "target": "Battery"},
  {"action": "screenshot", "annotate": true, "out": "battery.png"}
]
```

```console
$ agb run flow.json
```

---

## AI Agent Integration

### MCP Server (`agb mcp`)
Connect **`agb`** natively to **Claude Code, Claude Desktop, OpenCode, Antigravity, Cursor, or Codex** with zero extra dependencies:

```json
{
  "mcpServers": {
    "agb": {
      "command": "agb",
      "args": ["mcp"]
    }
  }
}
```

Exposes 12 compact typed tools (`agb_state`, `agb_inspect`, `agb_find`, `agb_tap`, `agb_type`, `agb_scroll`, `agb_key`, `agb_app`, `agb_dismiss`, `agb_wait`, `agb_screenshot`, `agb_device`) with inline PNG image blocks when screenshots are requested or triggered as OCR fallback.

### CLI & Repo Guide
- **[AGENTS.md](AGENTS.md)**: Architecture rules, conventions, and verification workflow for coding agents maintaining this repo.
- **Structured Output**: Append `--json` to any CLI command for deterministic machine parsing.
- **Popup Safety**: `agb dismiss` only taps close buttons attached to verified popup containers or explicit modal buttons, and keeps Android runtime permission prompts opt-in (`--allow-permissions`).

---

## Testing

Unit tests run completely offline (mocked `FastClient` / `AdbClient`, no device required):

```console
$ pytest tests/test_agb.py -v
```

---

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](.github/CONTRIBUTING.md) and our [Code of Conduct](.github/CODE_OF_CONDUCT.md) before opening a pull request. For security issues, see [SECURITY.md](.github/SECURITY.md). Full release history is tracked in [CHANGELOG.md](CHANGELOG.md).

## License

Released under the [MIT License](LICENSE).

## Author

- **hxxrith** — [https://github.com/hxxrith](https://github.com/hxxrith)
