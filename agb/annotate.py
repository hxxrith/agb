"""Screenshot capture and Set-of-Mark (@eN bounding box) annotation for vision agents."""

from __future__ import annotations

import io
import tempfile
import time
from pathlib import Path

from .adb import AdbClient, AdbError
from .fast import ensure_fast_client
from .ui import UiElement, UiSnapshot

PALETTE = [
    (220, 38, 38),   # red
    (37, 99, 235),   # blue
    (5, 150, 105),   # emerald
    (217, 119, 6),   # amber
    (124, 58, 237),  # violet
    (219, 39, 119),  # pink
    (8, 145, 178),   # cyan
]


def capture_screenshot_bytes(adb: AdbClient) -> bytes:
    fc = ensure_fast_client(adb)
    data = fc.screenshot_bytes()
    if not data or not (data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8")):
        raise AdbError("Fast daemon takeScreenshot did not return valid image data")
    return data


def save_screenshot(
    adb: AdbClient,
    *,
    out_path: str | Path | None = None,
    annotate_snapshot: UiSnapshot | None = None,
    interactive_only: bool = True,
    max_width: int = 0,
) -> dict[str, object]:
    """Capture a screenshot, optionally draw @eN Set-of-Mark boxes and downscale."""
    png_bytes = capture_screenshot_bytes(adb)

    if out_path is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        suffix = "-annotated" if annotate_snapshot else ""
        target_path = Path(tempfile.gettempdir()) / f"agb-shot-{stamp}{suffix}.png"
    else:
        target_path = Path(out_path).expanduser().resolve()
        target_path.parent.mkdir(parents=True, exist_ok=True)

    annotated_count = 0
    width = 0
    height = 0

    if annotate_snapshot is not None or max_width > 0:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as exc:
            raise AdbError("Pillow is required for --annotate or --max-width. Install with: pip install Pillow") from exc

        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        orig_w, orig_h = img.size

        if annotate_snapshot is not None:
            draw = ImageDraw.Draw(img)
            font = ImageFont.load_default()
            targets: list[UiElement] = [
                e for e in annotate_snapshot.elements if (e.interactive or not interactive_only)
            ]
            for idx, elem in enumerate(targets):
                color = PALETTE[idx % len(PALETTE)]
                x1, y1, x2, y2 = elem.bounds
                x1 = max(0, min(orig_w - 1, x1))
                y1 = max(0, min(orig_h - 1, y1))
                x2 = max(x1 + 1, min(orig_w - 1, x2))
                y2 = max(y1 + 1, min(orig_h - 1, y2))

                draw.rectangle([x1, y1, x2, y2], outline=color, width=2)
                tag = elem.ref
                bbox = draw.textbbox((0, 0), tag, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                pad = 3
                ly1 = max(0, y1 - th - pad * 2)
                lx1 = min(max(0, x1), max(0, orig_w - tw - pad * 2 - 1))
                lx2 = lx1 + tw + pad * 2
                ly2 = ly1 + th + pad * 2
                draw.rectangle([lx1, ly1, lx2, ly2], fill=color)
                draw.text((lx1 + pad, ly1 + pad), tag, fill=(255, 255, 255), font=font)
                annotated_count += 1

        if max_width > 0 and img.width > max_width:
            ratio = max_width / float(img.width)
            new_h = max(1, int(img.height * ratio))
            img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)

        width, height = img.size
        img.save(target_path, format="PNG", optimize=True)
    else:
        target_path.write_bytes(png_bytes)
        try:
            from PIL import Image
            with Image.open(io.BytesIO(png_bytes)) as img:
                width, height = img.size
        except Exception:
            pass

    return {
        "path": str(target_path),
        "width": width,
        "height": height,
        "annotated": annotate_snapshot is not None,
        "annotated_elements": annotated_count,
    }
