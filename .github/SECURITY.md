# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.7.x` (latest `main`) | Yes |
| `< 0.7.0` | No |

## Scope & Safe Use

`agb` operates over Android Debug Bridge (ADB) and local loopback HTTP ports (`127.0.0.1`). It is intended only for authorized automation, testing, and development on devices you own or have explicit permission to control.

- Local daemon ports (`127.0.0.1:19008+` and `127.0.0.1:19499`) bind strictly to loopback (`127.0.0.1`) and are not exposed to the LAN.
- OS runtime permission dialogs are never auto-accepted unless `--allow-permissions` is explicitly passed.

## Reporting a Vulnerability

Please **do not** open a public issue for security vulnerabilities.

Instead, report privately via [GitHub Security Advisories](https://github.com/hxxrith/agb/security/advisories/new) with:
- A clear description of the issue and potential impact
- Steps to reproduce or a minimal proof-of-concept
- Affected `agb` version, OS, and Python/Android environment

Reports will be acknowledged as promptly as possible and coordinated for a fix prior to public disclosure.
