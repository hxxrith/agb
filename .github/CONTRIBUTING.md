# Contributing to `agb`

Thank you for your interest in contributing to **agb (Agent Bridge)**!

## Getting Started

1. Fork the repository and create a feature branch from `main`:
   ```bash
   git checkout -b feat/your-feature
   ```
2. Install in editable mode with dev and vision extras:
   ```bash
   pip install -e ".[dev]"
   ```
3. Run the offline unit test suite:
   ```bash
   pytest tests/test_agb.py -v
   ```

## Guidelines

- Keep all new commands compatible with global `--json` and `-s/--serial` flags.
- Maintain offline unit tests for any new parser, CLI flag, or safety guard (mock `ensure_fast_client` / `AdbClient` so tests pass without a physical device).
- Never commit compiled binaries (`u2.apk`), virtual environments (`.venv/`), or device-specific secrets/logs.
- Follow conventional commit prefixes (`feat:`, `fix:`, `docs:`, `chore:`, `test:`).
- Update `README.md` (and `AGENTS.md` when architecture changes) alongside code changes.

## Pull Requests

- Keep pull requests focused on a single feature or bug fix.
- Verify `pytest tests/test_agb.py -v` passes locally before opening a PR.
- Include live device test notes (Android version & model) when changing ADB, RPC, OCR, or popup behavior.
