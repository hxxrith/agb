"""Safe, verified popup, overlay, modal, and permission dialog detection & dismissal for agb."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .adb import AdbClient
from .fast import ensure_fast_client
from .ui import UiElement, UiSnapshot, capture_snapshot

# Exact case-insensitive text / content-desc labels that dismiss modals/banners/prompts
DISMISS_TEXTS = {
    "close",
    "dismiss",
    "skip",
    "skip ad",
    "not now",
    "no thanks",
    "no, thanks",
    "later",
    "maybe later",
    "remind me later",
    "cancel",
    "got it",
    "ok",
    "okay",
    "i know",
    "understand",
    "close ad",
    "tutup",
    "nanti",
    "batal",
    "langkau",
    "x",
    "×",
    "✕",
    "✖",
}

# Resource-id short-name tokens that explicitly denote a close/dismiss button
DISMISS_ID_TOKENS = (
    "popup_close",
    "dialog_close",
    "ad_close",
    "banner_close",
    "close_btn",
    "btn_close",
    "iv_close",
    "img_close",
    "close_button",
    "dismiss_btn",
    "btn_dismiss",
    "skip_btn",
    "btn_skip",
    "cancel_btn",
    "btn_cancel",
)

# Resource-id tokens that prove an actual popup/overlay/modal container is on screen
POPUP_CONTAINER_TOKENS = (
    "popup_banner",
    "popup_image",
    "popup_window",
    "popup_container",
    "interstitial",
    "promo_dialog",
    "ad_container",
    "modal_container",
)

PERMISSION_PACKAGES = {
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.android.packageinstaller",
    "com.google.android.packageinstaller",
    "com.vivo.permissionmanager",
    "com.lbe.security.miui",
}

PERMISSION_ALLOW_IDS = (
    "permission_allow_foreground_only_button",
    "permission_allow_button",
    "permission_allow_one_time_button",
)

PERMISSION_ALLOW_TEXTS = {
    "while using the app",
    "only this time",
    "allow",
    "benarkan",
    "semasa menggunakan apl",
}


@dataclass(frozen=True)
class PopupCandidate:
    element: UiElement
    reason: str
    kind: str  # "permission" | "popup_banner" | "close_id" | "dialog_button"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "reason": self.reason,
            "ref": self.element.ref,
            "text": self.element.text,
            "content_desc": self.element.content_desc,
            "short_id": self.element.short_id,
            "bounds": list(self.element.bounds),
            "center": list(self.element.center),
        }


def _elem_size(e: UiElement) -> tuple[int, int]:
    x1, y1, x2, y2 = e.bounds
    return (x2 - x1, y2 - y1)


def _is_dialog_context(snapshot: UiSnapshot) -> bool:
    """Heuristic: returns True if the hierarchy looks like an alert/modal dialog rather than a normal page."""
    # Small element count with an alert/dialog package or Android AlertDialog IDs
    for e in snapshot.elements:
        sid = e.short_id.lower()
        if sid in {"alerttitle", "parentpanel", "buttonpanel", "button1", "button2"}:
            return True
        if "dialog" in sid or "popup" in sid or "modal" in sid:
            return True
    # Compact overlay (e.g., RN modal with backdrop [0,0,W,H] + OK/Cancel)
    if len(snapshot.elements) <= 25:
        for e in snapshot.elements:
            if e.text.strip().lower() in DISMISS_TEXTS:
                return True
    return False


def detect_popup(
    snapshot: UiSnapshot, *, allow_permissions: bool = False
) -> PopupCandidate | None:
    """Detect a dismissible popup, banner close button, modal, or permission dialog.

    Designed for high precision (zero false positives on normal home/feed screens):
    1. System permission prompts (only acted on if `allow_permissions=True`).
    2. Verified promo/popup container (`popup_banner_image`, etc.) + adjacent small close icon.
    3. Explicit close/dismiss resource-id (`btn_close`, `popup_close`, etc.).
    4. Exact dismiss button text/content-desc (`Close`, `Dismiss`, `Skip`, `Not now`, `OK`, etc.).
    """
    elements = snapshot.elements
    if not elements:
        return None

    # 1. OS Runtime Permission Dialog
    is_perm_pkg = snapshot.package in PERMISSION_PACKAGES or any(
        e.package in PERMISSION_PACKAGES for e in elements
    )
    if is_perm_pkg:
        if not allow_permissions:
            return None
        for e in elements:
            if not e.clickable:
                continue
            sid = e.short_id.lower()
            txt = e.text.strip().lower()
            if any(tok in sid for tok in PERMISSION_ALLOW_IDS) or txt in PERMISSION_ALLOW_TEXTS:
                return PopupCandidate(e, f"permission allow ({e.text or e.short_id})", "permission")
        return None

    # 2. Verified promo/popup banner container + adjacent small clickable close button
    for container in elements:
        sid = container.short_id.lower()
        if any(tok in sid for tok in POPUP_CONTAINER_TOKENS):
            cw, ch = _elem_size(container)
            if cw < 200 or ch < 200:
                continue
            cx1, cy1, cx2, cy2 = container.bounds
            mid_x = (cx1 + cx2) // 2
            # Search for a small clickable close icon near top-right corner OR bottom-center
            for cand in elements:
                if cand.ref == container.ref or not cand.clickable:
                    continue
                w, h = _elem_size(cand)
                if w > 140 or h > 140 or w < 20 or h < 20:
                    continue
                bx, by = cand.center
                near_top_right = (cx2 - 100) <= bx <= (cx2 + 80) and (cy1 - 80) <= by <= (cy1 + 100)
                near_bottom_center = (mid_x - 90) <= bx <= (mid_x + 90) and (cy2 - 40) <= by <= (cy2 + 160)
                if near_top_right or near_bottom_center:
                    return PopupCandidate(
                        cand,
                        f"close button for {container.short_id}",
                        "popup_banner",
                    )

    # 3. Explicit close/dismiss resource-id on a clickable element
    for e in elements:
        if not e.clickable:
            continue
        sid = e.short_id.lower()
        if sid and any(tok in sid for tok in DISMISS_ID_TOKENS):
            return PopupCandidate(e, f"explicit close id={e.short_id}", "close_id")

    # 4. Exact dismiss text / content-desc
    # Strong labels work anywhere; generic labels ("ok", "cancel") require clickable or dialog context
    dialog_ctx = _is_dialog_context(snapshot)
    strong_labels = {
        "close",
        "dismiss",
        "skip",
        "skip ad",
        "not now",
        "no thanks",
        "no, thanks",
        "maybe later",
        "remind me later",
        "got it",
        "close ad",
        "×",
        "✕",
        "✖",
    }
    for e in elements:
        txt = e.text.strip().lower()
        desc = e.content_desc.strip().lower()
        label = txt or desc
        if not label:
            continue
        if label in strong_labels and (e.clickable or dialog_ctx):
            return PopupCandidate(e, f"dismiss label {label!r}", "dialog_button")
        if label in DISMISS_TEXTS and dialog_ctx:
            # In RN modals, the TextView ("OK") is often inside a clickable wrapper; tapping its center works
            return PopupCandidate(e, f"dialog button {label!r}", "dialog_button")

    return None


def dismiss_popups(
    adb: AdbClient,
    *,
    max_attempts: int = 3,
    allow_permissions: bool = False,
    dry_run: bool = False,
    wait_after_ms: int = 450,
) -> dict[str, Any]:
    """Iteratively detect and dismiss up to `max_attempts` stacked popups/dialogs."""
    fc = ensure_fast_client(adb)
    dismissed: list[dict[str, Any]] = []

    for _ in range(max(1, max_attempts)):
        snap = capture_snapshot(adb, save=True, fast=fc)
        cand = detect_popup(snap, allow_permissions=allow_permissions)
        if cand is None:
            break
        entry = cand.to_dict()
        if dry_run:
            entry["tapped"] = False
            dismissed.append(entry)
            break
        cx, cy = cand.element.center
        fc.click(cx, cy)
        entry["tapped"] = True
        dismissed.append(entry)
        time.sleep(wait_after_ms / 1000.0)

    return {
        "action": "dismiss",
        "dry_run": dry_run,
        "count": len(dismissed),
        "dismissed": dismissed,
    }
