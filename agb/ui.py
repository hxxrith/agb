"""Semantic Android UI hierarchy parsing, @eN ref cache, and target resolution."""

from __future__ import annotations

import json
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError
from .fast import FastClient, ensure_fast_client
from .headless import get_active_display_id

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
REF_RE = re.compile(r"^@?e(\d+)$", re.IGNORECASE)
COORD_RE = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\s*$")


@dataclass
class UiElement:
    ref: str
    role: str
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    bounds: tuple[int, int, int, int]
    clickable: bool = False
    long_clickable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    editable: bool = False
    enabled: bool = True
    focused: bool = False
    selected: bool = False
    password: bool = False

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def label(self) -> str:
        if self.text and self.content_desc and self.text != self.content_desc:
            return f"{self.text} ({self.content_desc})"
        return self.text or self.content_desc or self.short_id or self.role

    @property
    def short_id(self) -> str:
        if "/" in self.resource_id:
            return self.resource_id.split("/", 1)[1]
        return self.resource_id

    @property
    def interactive(self) -> bool:
        return (
            self.clickable
            or self.long_clickable
            or self.scrollable
            or self.checkable
            or self.editable
        )

    def flags_list(self) -> list[str]:
        flags: list[str] = []
        if self.editable:
            flags.append("edit")
        if self.clickable:
            flags.append("click")
        if self.long_clickable and not self.clickable:
            flags.append("longclick")
        if self.scrollable:
            flags.append("scroll")
        if self.checkable:
            flags.append("checked" if self.checked else "unchecked")
        if self.focused:
            flags.append("focused")
        if self.selected:
            flags.append("selected")
        if not self.enabled:
            flags.append("disabled")
        if self.password:
            flags.append("password")
        return flags

    def to_dict(self) -> dict[str, Any]:
        cx, cy = self.center
        return {
            "ref": self.ref,
            "role": self.role,
            "text": self.text,
            "content_desc": self.content_desc,
            "resource_id": self.resource_id,
            "short_id": self.short_id,
            "class": self.class_name,
            "package": self.package,
            "bounds": list(self.bounds),
            "center": [cx, cy],
            "interactive": self.interactive,
            "flags": self.flags_list(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UiElement":
        flags = set(data.get("flags", []))
        b = data["bounds"]
        return cls(
            ref=data["ref"],
            role=data.get("role", "view"),
            text=data.get("text", ""),
            content_desc=data.get("content_desc", ""),
            resource_id=data.get("resource_id", ""),
            class_name=data.get("class", ""),
            package=data.get("package", ""),
            bounds=(int(b[0]), int(b[1]), int(b[2]), int(b[3])),
            clickable="click" in flags,
            long_clickable="longclick" in flags,
            scrollable="scroll" in flags,
            checkable=("checked" in flags or "unchecked" in flags),
            checked="checked" in flags,
            editable="edit" in flags,
            enabled="disabled" not in flags,
            focused="focused" in flags,
            selected="selected" in flags,
            password="password" in flags,
        )

    def format_line(self) -> str:
        x1, y1, x2, y2 = self.bounds
        parts = [f"{self.ref}", f"[{self.role}]"]
        if self.text:
            parts.append(f'"{self.text}"')
        if self.content_desc and self.content_desc != self.text:
            parts.append(f'desc="{self.content_desc}"')
        if self.short_id:
            parts.append(f"id={self.short_id}")
        flags = self.flags_list()
        if flags:
            parts.append(f"({','.join(flags)})")
        parts.append(f"[{x1},{y1},{x2},{y2}]")
        return " ".join(parts)


@dataclass
class UiSnapshot:
    serial: str
    timestamp: float
    package: str
    elements: list[UiElement] = field(default_factory=list)
    webview_opaque: bool = False
    truncated: bool = False
    total_elements: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "serial": self.serial,
            "timestamp": self.timestamp,
            "package": self.package,
            "count": len(self.elements),
            "total_elements": self.total_elements or len(self.elements),
            "truncated": self.truncated,
            "webview_opaque": self.webview_opaque,
            "elements": [e.to_dict() for e in self.elements],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UiSnapshot":
        els = [UiElement.from_dict(e) for e in data.get("elements", [])]
        return cls(
            serial=data.get("serial", ""),
            timestamp=float(data.get("timestamp", 0.0)),
            package=data.get("package", ""),
            elements=els,
            webview_opaque=bool(data.get("webview_opaque", False)),
            truncated=bool(data.get("truncated", False)),
            total_elements=int(data.get("total_elements", len(els))),
        )

    def by_ref(self, ref: str) -> UiElement | None:
        m = REF_RE.match(ref.strip())
        if not m:
            return None
        norm = f"@e{int(m.group(1))}"
        for elem in self.elements:
            if elem.ref == norm:
                return elem
        return None


def _cache_dir() -> Path:
    base = Path(os.environ.get("AGB_CACHE_DIR") or (Path.home() / ".agb" / "cache"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _cache_path(serial: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", serial)
    return _cache_dir() / f"{safe}.json"


def save_snapshot(snapshot: UiSnapshot) -> Path:
    path = _cache_path(snapshot.serial)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def load_snapshot(serial: str) -> UiSnapshot | None:
    path = _cache_path(serial)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return UiSnapshot.from_dict(data)
    except (OSError, ValueError, KeyError):
        return None


def load_latest_snapshot(serial: str | None = None) -> UiSnapshot | None:
    """Load cached snapshot for `serial`, or the most recently modified cached snapshot without invoking adb."""
    if serial:
        return load_snapshot(serial)
    cands = [
        p
        for p in _cache_dir().glob("*.json")
        if not p.name.endswith(".headless.json")
        and not p.name.endswith(".daemon.json")
        and not p.name.endswith(".tmp")
    ]
    if not cands:
        return None
    newest = max(cands, key=lambda p: p.stat().st_mtime)
    try:
        data = json.loads(newest.read_text(encoding="utf-8"))
        return UiSnapshot.from_dict(data)
    except (OSError, ValueError, KeyError):
        return None


def _bool_attr(node: ET.Element, name: str) -> bool:
    return node.attrib.get(name, "").lower() == "true"


def _parse_bounds(raw: str) -> tuple[int, int, int, int] | None:
    m = BOUNDS_RE.match(raw or "")
    if not m:
        return None
    x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _infer_role(class_name: str, *, editable: bool, checkable: bool, scrollable: bool, clickable: bool) -> str:
    short = class_name.rsplit(".", 1)[-1].lower()
    if editable or "edittext" in short or "autocomplete" in short:
        return "input"
    if "switch" in short or "toggle" in short:
        return "switch"
    if "checkbox" in short:
        return "checkbox"
    if "radiobutton" in short:
        return "radio"
    if "imagebutton" in short or "floatingactionbutton" in short:
        return "button"
    if "button" in short:
        return "button"
    if "tab" in short:
        return "tab"
    if "seekbar" in short or "progressbar" in short:
        return "slider"
    if "recyclerview" in short or "listview" in short or "scrollview" in short or "viewpager" in short:
        return "scroll"
    if "imageview" in short:
        return "image" if not clickable else "icon"
    if "textview" in short:
        return "text" if not clickable else "button"
    if checkable:
        return "check"
    if scrollable:
        return "scroll"
    if clickable:
        return "item"
    return "view"


CHROME_PACKAGE_TOKENS = ("inputmethod", "keyboard", "gboard", "swiftkey", ".ime")


def _is_ime_package(package: str) -> bool:
    pl = (package or "").lower()
    return any(tok in pl for tok in CHROME_PACKAGE_TOKENS)


def parse_ui_xml(
    xml_text: str,
    *,
    serial: str = "",
    interactive_only: bool = False,
    include_all: bool = False,
    max_elements: int = 200,
    tail: bool = False,
) -> UiSnapshot:
    """Parse Android UIAutomator XML into a flat semantic UiSnapshot with @eN refs.

    By default (when `include_all=False`), filters out soft-keyboard (IME) nodes and
    `com.android.systemui` status-bar chrome whenever a real foreground app is present.
    """
    xml_start = xml_text.find("<?xml")
    if xml_start == -1:
        xml_start = xml_text.find("<hierarchy")
    if xml_start == -1:
        raise AdbError(f"Invalid UI hierarchy XML: {xml_text[:200]!r}")
    cleaned = xml_text[xml_start:].strip()
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise AdbError(f"Failed to parse UI hierarchy XML: {exc}") from exc

    all_nodes = list(root.iter("node"))
    pkg_counts: dict[str, int] = {}
    for node in all_nodes:
        pkg = (node.attrib.get("package") or "").strip()
        if pkg and pkg != "com.android.systemui" and not _is_ime_package(pkg):
            pkg_counts[pkg] = pkg_counts.get(pkg, 0) + 1

    has_foreground_app = bool(pkg_counts)
    elements: list[UiElement] = []

    for node in all_nodes:
        bounds = _parse_bounds(node.attrib.get("bounds", ""))
        if not bounds:
            continue

        package = (node.attrib.get("package") or "").strip()
        if not include_all and has_foreground_app:
            if package == "com.android.systemui" or _is_ime_package(package):
                continue

        text = (node.attrib.get("text") or "").strip()
        content_desc = (node.attrib.get("content-desc") or "").strip()
        resource_id = (node.attrib.get("resource-id") or "").strip()
        class_name = (node.attrib.get("class") or "").strip()

        clickable = _bool_attr(node, "clickable")
        long_clickable = _bool_attr(node, "long-clickable")
        scrollable = _bool_attr(node, "scrollable")
        checkable = _bool_attr(node, "checkable")
        checked = _bool_attr(node, "checked")
        enabled = _bool_attr(node, "enabled") if "enabled" in node.attrib else True
        focused = _bool_attr(node, "focused")
        selected = _bool_attr(node, "selected")
        password = _bool_attr(node, "password")
        editable = "edittext" in class_name.lower() or "autocomplete" in class_name.lower()

        is_interactive = clickable or long_clickable or scrollable or checkable or editable
        has_content = bool(text or content_desc)

        if interactive_only and not is_interactive:
            continue
        if not include_all and not (is_interactive or has_content):
            continue

        role = _infer_role(
            class_name,
            editable=editable,
            checkable=checkable,
            scrollable=scrollable,
            clickable=clickable,
        )

        ref = f"@e{len(elements) + 1}"
        elements.append(
            UiElement(
                ref=ref,
                role=role,
                text=text,
                content_desc=content_desc,
                resource_id=resource_id,
                class_name=class_name,
                package=package,
                bounds=bounds,
                clickable=clickable,
                long_clickable=long_clickable,
                scrollable=scrollable,
                checkable=checkable,
                checked=checked,
                editable=editable,
                enabled=enabled,
                focused=focused,
                selected=selected,
                password=password,
            )
        )
    total_elements = len(elements)
    truncated = False
    if max_elements > 0 and len(elements) > max_elements:
        truncated = True
        elements = elements[-max_elements:] if tail else elements[:max_elements]

    dominant_pkg = max(pkg_counts.items(), key=lambda kv: kv[1])[0] if pkg_counts else ""
    # Detect opaque WebView/browser pages where UIAutomator only sees outer chrome (<20 elements)
    is_browser_pkg = dominant_pkg in {
        "com.android.chrome",
        "org.mozilla.firefox",
        "com.brave.browser",
        "com.microsoft.emmx",
    }
    has_webview_node = any(
        "webview" in (n.attrib.get("class") or "").lower()
        or "web_view" in (n.attrib.get("resource-id") or "").lower()
        for n in all_nodes
    )
    webview_opaque = (is_browser_pkg or has_webview_node) and total_elements <= 20

    return UiSnapshot(
        serial=serial,
        timestamp=time.time(),
        package=dominant_pkg,
        elements=elements,
        webview_opaque=webview_opaque,
        truncated=truncated,
        total_elements=total_elements,
    )


def dump_ui_xml(
    adb: AdbClient,
    *,
    compressed: bool = False,
    fast: FastClient | None = None,
    display_id: int | None = None,
) -> str:
    """Dump the current Android UI hierarchy XML via the persistent fast RPC daemon."""
    fc = fast or ensure_fast_client(adb)
    did = display_id if display_id is not None else get_active_display_id(fc.serial or adb._explicit_serial)
    return fc.dump_hierarchy(compressed=compressed, display_id=did)


def capture_snapshot(
    adb: AdbClient,
    *,
    interactive_only: bool = False,
    include_all: bool = False,
    max_elements: int = 200,
    tail: bool = False,
    compressed: bool = False,
    save: bool = True,
    fast: FastClient | None = None,
    display_id: int | None = None,
) -> UiSnapshot:
    fc = fast or ensure_fast_client(adb)
    serial = fc.serial or adb.resolve_serial()
    did = display_id if display_id is not None else get_active_display_id(serial)
    snap: UiSnapshot | None = None
    # Retry once if Android returned a transient empty hierarchy mid-animation/tab transition
    for attempt in range(2):
        xml_text = dump_ui_xml(adb, compressed=compressed, fast=fc, display_id=did)
        snap = parse_ui_xml(
            xml_text,
            serial=serial,
            interactive_only=interactive_only,
            include_all=include_all,
            max_elements=max_elements,
            tail=tail,
        )
        if snap.elements or attempt == 1:
            break
        time.sleep(0.28)
    assert snap is not None
    if save:
        save_snapshot(snap)
    return snap


def find_elements(snapshot: UiSnapshot, query: str) -> list[UiElement]:
    """Match elements by ref, id:<res_id>, text:<str>, class:<str>, or plain substring."""
    q = query.strip()
    if not q:
        return []

    if REF_RE.match(q):
        elem = snapshot.by_ref(q)
        return [elem] if elem else []

    mode = "any"
    needle = q
    if ":" in q:
        prefix, rest = q.split(":", 1)
        if prefix.lower() in {"id", "text", "desc", "class", "role"}:
            mode = prefix.lower()
            needle = rest.strip()

    nl = needle.lower()
    exact: list[UiElement] = []
    partial: list[UiElement] = []

    for elem in snapshot.elements:
        if mode == "id":
            if elem.resource_id.lower() == nl or elem.short_id.lower() == nl:
                exact.append(elem)
            elif nl in elem.resource_id.lower():
                partial.append(elem)
        elif mode == "text":
            if elem.text.lower() == nl:
                exact.append(elem)
            elif nl in elem.text.lower():
                partial.append(elem)
        elif mode == "desc":
            if elem.content_desc.lower() == nl:
                exact.append(elem)
            elif nl in elem.content_desc.lower():
                partial.append(elem)
        elif mode == "class":
            if elem.class_name.lower().endswith(nl):
                exact.append(elem)
            elif nl in elem.class_name.lower():
                partial.append(elem)
        elif mode == "role":
            if elem.role.lower() == nl:
                exact.append(elem)
        else:
            if (
                elem.text.lower() == nl
                or elem.content_desc.lower() == nl
                or elem.short_id.lower() == nl
                or elem.resource_id.lower() == nl
            ):
                exact.append(elem)
            elif (
                nl in elem.text.lower()
                or nl in elem.content_desc.lower()
                or nl in elem.resource_id.lower()
            ):
                partial.append(elem)

    # Prefer interactive elements first within exact/partial tiers
    exact.sort(key=lambda e: (not e.interactive,))
    partial.sort(key=lambda e: (not e.interactive,))
    return exact + partial


def resolve_target(
    adb: AdbClient,
    target: str,
    *,
    fresh: bool = False,
    index: int = 0,
) -> tuple[int, int, UiElement | None]:
    """Resolve @eN, x,y coordinates, id:..., text:..., or plain query into (x, y, element)."""
    t = target.strip()

    coord_match = COORD_RE.match(t)
    if coord_match:
        return int(coord_match.group(1)), int(coord_match.group(2)), None

    fc = ensure_fast_client(adb)
    serial = fc.serial or adb.resolve_serial()

    if REF_RE.match(t):
        snap = capture_snapshot(adb) if fresh else load_snapshot(serial)
        if snap is None:
            raise AdbError(
                f"No cached snapshot for {serial} to resolve {t}. Run `agb snapshot` first."
            )
        elem = snap.by_ref(t)
        if elem is None:
            raise AdbError(
                f"Ref {t} not found in cached snapshot ({len(snap.elements)} elements). Run `agb snapshot` to refresh."
            )
        cx, cy = elem.center
        return cx, cy, elem

    snap = capture_snapshot(adb) if fresh else (load_snapshot(serial) or capture_snapshot(adb))
    matches = find_elements(snap, t)
    if not matches and not fresh:
        snap = capture_snapshot(adb)
        matches = find_elements(snap, t)

    if not matches:
        raise AdbError(f"Element not found matching {target!r}")
    if index >= len(matches):
        raise AdbError(f"Match index {index} out of range (found {len(matches)} matches for {target!r})")

    chosen = matches[index]
    cx, cy = chosen.center
    return cx, cy, chosen
