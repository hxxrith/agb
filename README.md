# agb (Agent Bridge)

An `adb`-like shell CLI purpose-built for AI coding agents to inspect and control Android apps on connected devices.

## Quick Start

```bash
agb devices
agb state
agb snapshot --interactive
agb tap @e3
agb type "hello world" --target @e5 --enter
agb screenshot --annotate --max-width 720
```

Every command supports `--json` (before or after the subcommand) and `-s <serial>` (or `AGB_SERIAL`).

## Core Commands

### Observation
- `agb devices` — list connected Android devices
- `agb state` — compact device state (foreground app, resolution, screen/wake, battery, keyboard)
- `agb current` — current foreground `package/activity`
- `agb snapshot` (`snap`) — semantic UI tree with `@e1`, `@e2`, ... element refs (cached per device in `~/.agb/cache/`, filters out status bar & soft keyboard by default)
  - `-i / --interactive`, `-a / --all` (includes status bar, keyboard & layout containers), `--max N`, `--tail` (keep last N elements for chats/logs), `--compressed`
- `agb find <query>` — find elements by text, `id:<res_id>`, `desc:<content_desc>`, `role:<role>`, or `class:<class>`
- `agb screenshot` (`shot`) — capture PNG screenshot
  - `--annotate` draws Set-of-Mark `@eN` bounding boxes (requires Pillow)
  - `--max-width 720` downscales for token efficiency
  - `-o <path>` sets output file
- `agb notifications` (`notifs`) — list active notifications
- `agb clipboard [text]` (`clip`) — read or write clipboard (`cmd clipboard`)

### Interaction
- `agb tap <target>` — tap `@eN`, `"Text"`, `id:<res_id>`, or `x,y`
- `agb longpress <target> [--ms 800]` — long-press target
- `agb type <text> [-t <target>] [--clear] [--enter] [--hide-keyboard]` — safely type text (handles spaces and shell metacharacters, optionally dismisses soft keyboard)
- `agb hide-keyboard` — dismiss soft keyboard only if currently visible
- `agb swipe <up|down|left|right|x1,y1,x2,y2> [--ms 300] [--distance 0.6]` — raw finger swipe
- `agb scroll <down|up|left|right>` — viewport scroll (`scroll down` drags finger up)
- `agb scroll-until <query> [--dir down] [--max 10]` — fast single-process scroll loop until element appears
- `agb key <name|code>` — semantic key (`back`, `home`, `recents`, `enter`, `del`, `tab`, `power`, `volup`, `voldown`, `wake`, `sleep`, ...) or keycode
- Shortcuts: `agb back`, `agb home`, `agb recents`, `agb wake`, `agb sleep`

### Apps, Popups, Wait & Macros
- `agb apps [-3] [-f <filter>]` — list installed packages
- `agb open <pkg|fuzzy|pkg/activity|url> [--dismiss] [--allow-permissions]` — launch app or URL (optionally auto-dismiss startup popups)
- `agb close <pkg>` — force-stop app
- `agb dismiss [--max 3] [--allow-permissions] [--dry-run]` (`popup`, `unblock`) — safely detect & dismiss promo banners, modals, dialogs, and (opt-in) OS permission prompts
- `agb wait <query> [--timeout 10] [--gone]` — poll UI tree until element appears/disappears
- `agb run <steps.json|->` — run deterministic JSON action sequence from file or stdin (`-`)
- `agb do "<cmd1>" "<cmd2>" ...` — chain multiple `agb` subcommands in a single process (zero Python startup tax between steps)

### Persistent On-Device RPC Daemon (Always On by Default)
`agb` runs exclusively on its fast on-device `uiautomator2` JSON-RPC backend over `adb forward` (auto-started on the first UI/input command; zero APK install prompts).
- `agb daemon start` — pre-start the on-device RPC server
- `agb daemon status` — check daemon health and ping latency
- `agb daemon restart` — restart the on-device RPC server
- `agb daemon stop` — stop the on-device server and remove port forwarding

### Escape Hatch
- `agb shell <cmd...>` — run raw `adb shell` command
- `agb adb <args...>` — raw passthrough to underlying `adb`
