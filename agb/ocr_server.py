"""Persistent local HTTP worker keeping indra-ocr (OrtOCR) warm in RAM for ~10x faster agb inspect."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_OCR_PORT = 19499


def load_warm_ocr(threads: int = 6):
    # Prefer offline HF cache once models are already downloaded to avoid network checks
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    import indra_ocr

    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        mdir = indra_ocr.model_dir()
    except Exception:
        os.environ.pop("HF_HUB_OFFLINE", None)
        mdir = indra_ocr.model_dir()

    ocr = indra_ocr.OrtOCR(mdir, threads=threads, adaptive=False)
    # Disable orient/order models (Android screenshots are always upright, zero skew)
    ocr.orient = None
    ocr.order = None
    return ocr


def run_ocr_on_bytes(ocr, img_bytes: bytes, *, max_width: int = 540) -> dict:
    import cv2
    import numpy as np

    t0 = time.perf_counter()
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError("Failed to decode image bytes")

    orig_h, orig_w = gray.shape[:2]
    scale_x = 1.0
    scale_y = 1.0
    work = gray
    if max_width > 0 and orig_w > max_width:
        new_w = int(max_width)
        new_h = max(1, int(round(orig_h * (new_w / float(orig_w)))))
        work = cv2.resize(gray, (new_w, new_h), interpolation=cv2.INTER_AREA)
        scale_x = orig_w / float(new_w)
        scale_y = orig_h / float(new_h)

    boxes = ocr.detect(work)
    lines_out: list[dict] = []
    if len(boxes):
        rec = ocr.recognize(work, boxes)
        for box, (text, conf, _toks) in zip(boxes, rec):
            t = (text or "").strip()
            if not t:
                continue
            x1 = round(float(box[0]) * scale_x, 1)
            y1 = round(float(box[1]) * scale_y, 1)
            x2 = round(float(box[2]) * scale_x, 1)
            y2 = round(float(box[3]) * scale_y, 1)
            lines_out.append({"box": [x1, y1, x2, y2], "text": t, "conf": round(float(conf), 4)})

        # Natural top-to-bottom, left-to-right order (group roughly by 18px row bands)
        lines_out.sort(key=lambda ln: (int(ln["box"][1] // 18), ln["box"][0]))

    total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "page": 0,
        "source": "indra_ocr_warm",
        "device_size": [orig_w, orig_h],
        "lines": lines_out,
        "timings": {"total_ms": total_ms},
    }


def serve(host: str = "127.0.0.1", port: int = DEFAULT_OCR_PORT, threads: int = 6) -> None:
    ocr = load_warm_ocr(threads=threads)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/ping"):
                self._send_json(200, {"ok": True, "pid": os.getpid()})
                return
            self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/shutdown":
                self._send_json(200, {"ok": True, "status": "shutting_down"})
                sys.exit(0)
            if parsed.path != "/ocr":
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                self._send_json(400, {"ok": False, "error": "empty image body"})
                return
            img_bytes = self.rfile.read(length)
            qs = parse_qs(parsed.query)
            max_width = int(qs.get("max_width", ["540"])[0])
            try:
                res = run_ocr_on_bytes(ocr, img_bytes, max_width=max_width)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    server = HTTPServer((host, port), Handler)
    server.serve_forever()


def main() -> int:
    p = argparse.ArgumentParser(description="agb persistent local indra-ocr HTTP worker")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=DEFAULT_OCR_PORT)
    p.add_argument("--threads", type=int, default=6)
    args = p.parse_args()
    serve(host=args.host, port=args.port, threads=args.threads)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
