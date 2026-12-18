"""Persistent local HTTP worker keeping indra-ocr (OrtOCR) warm in RAM for ~10x faster agb inspect."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_OCR_PORT = 19499
LOOPBACK = "127.0.0.1"
MAX_BODY_BYTES = 24 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_EDGE = 8192
MAX_OCR_WIDTH = 2048
REQUEST_TIMEOUT = 5.0
_TOKEN_RE = re.compile(r"[0-9a-f]{64}\Z")
_NONCE_RE = re.compile(r"[0-9a-f]{32}\Z")


def _private_entry(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise OSError("Unexpected OCR worker state file type")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise OSError("OCR worker state must be private to the current user")


def _token_path(port: int, *, create: bool = False) -> Path:
    # Windows uses the user's LocalAppData directory and its inherited profile ACL.
    profile = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" and os.environ.get("LOCALAPPDATA") else Path.home()
    directory = profile / ".agb-ocr"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    _private_entry(directory, directory=True)
    return directory / f"{port}.token"


def read_worker_token(port: int) -> str | None:
    try:
        path = _token_path(port)
        _private_entry(path, directory=False)
        with path.open("r", encoding="ascii") as handle:
            token = handle.read(65)
        return token if _TOKEN_RE.fullmatch(token) else None
    except (OSError, UnicodeError):
        return None


def _write_worker_token(port: int, token: str) -> Path:
    path = _token_path(port, create=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(token)
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def worker_proof(token: str, nonce: str, *, role: str) -> str:
    """Separate client and worker proofs so an unrelated local listener cannot reflect them."""
    return hmac.new(bytes.fromhex(token), f"agb-ocr-v1:{role}:{nonce}".encode("ascii"), hashlib.sha256).hexdigest()


def _screen_dimensions(image: bytes) -> tuple[int, int]:
    if image.startswith(b"\x89PNG\r\n\x1a\n") and image[8:16] == b"\0\0\0\rIHDR" and len(image) >= 33:
        return int.from_bytes(image[16:20], "big"), int.from_bytes(image[20:24], "big")
    if image.startswith(b"\xff\xd8"):
        # Only the baseline/progressive JPEG formats expected from screenshot encoders.
        pos = 2
        while pos < len(image) and image[pos] == 0xff:
            while pos < len(image) and image[pos] == 0xff:
                pos += 1
            if pos + 3 > len(image):
                break
            marker = image[pos]
            pos += 1
            if marker in (0, 0xd8, 0xd9, 0xda):
                break
            size = int.from_bytes(image[pos:pos + 2], "big")
            if size < 2 or pos + size > len(image):
                break
            if marker in (0xc0, 0xc1, 0xc2) and size >= 8:
                return int.from_bytes(image[pos + 5:pos + 7], "big"), int.from_bytes(image[pos + 3:pos + 5], "big")
            pos += size
    raise ValueError("Expected a PNG or JPEG screenshot")


def _validate_dimensions(width: int, height: int) -> None:
    if not (0 < width <= MAX_IMAGE_EDGE and 0 < height <= MAX_IMAGE_EDGE and width * height <= MAX_IMAGE_PIXELS):
        raise ValueError("Screenshot dimensions exceed the OCR limit")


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
    _validate_dimensions(*_screen_dimensions(img_bytes))
    if not 0 <= max_width <= MAX_OCR_WIDTH:
        raise ValueError("Invalid OCR target width")

    import cv2
    import numpy as np

    t0 = time.perf_counter()
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError("Failed to decode image bytes")

    orig_h, orig_w = gray.shape[:2]
    _validate_dimensions(orig_w, orig_h)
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


class LocalOCRServer(HTTPServer):
    # No port sharing on Windows. Windows has different semantics for SO_REUSEADDR.
    allow_reuse_address = os.name != "nt"
    stop_requested = False

    def server_bind(self) -> None:
        if os.name == "nt":
            import socket

            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(REQUEST_TIMEOUT)
        return sock, addr


def serve(host: str = LOOPBACK, port: int = DEFAULT_OCR_PORT, threads: int = 6) -> None:
    if host != LOOPBACK:
        raise ValueError("The OCR worker must bind to 127.0.0.1")
    token = secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict, *, keep_alive: bool = False) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            if not keep_alive:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _expected_host(self) -> bool:
            return self.headers.get_all("Host") == [f"{LOOPBACK}:{self.server.server_port}"]

        def _authorized(self) -> bool:
            auth = self.headers.get_all("Authorization") or []
            return self._expected_host() and len(auth) == 1 and hmac.compare_digest(
                auth[0].encode("latin-1"), f"Bearer {token}".encode("ascii")
            )

        def do_GET(self) -> None:  # noqa: N802
            nonce = self.headers.get("X-AGB-Challenge", "")
            proof = self.headers.get("X-AGB-Proof", "")
            if (
                self.path != "/ping"
                or not self._expected_host()
                or self.headers.get_all("Content-Length") is not None
                or self.headers.get_all("Transfer-Encoding") is not None
                or not _NONCE_RE.fullmatch(nonce)
                or not _TOKEN_RE.fullmatch(proof)
                or not hmac.compare_digest(proof, worker_proof(token, nonce, role="client"))
            ):
                self._send_json(403, {"error": "request not authorized"})
                return
            self._send_json(200, {"ok": True, "proof": worker_proof(token, nonce, role="worker")}, keep_alive=True)

        def handle_expect_100(self) -> bool:
            self._send_json(417, {"error": "Expect header not supported"})
            return False

        def _read_image(self, size: int) -> bytes:
            deadline = time.monotonic() + REQUEST_TIMEOUT
            data = bytearray()
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(64 * 1024, size - len(data)))
                if not chunk:
                    raise ValueError("incomplete request body")
                data.extend(chunk)
            self.connection.settimeout(REQUEST_TIMEOUT)
            return bytes(data)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(403, {"error": "request not authorized"})
                return
            if self.headers.get_all("Transfer-Encoding") is not None:
                self._send_json(400, {"error": "invalid transfer encoding"})
                return
            lengths = self.headers.get_all("Content-Length") or []
            if self.path == "/shutdown":
                if lengths not in ([], ["0"]):
                    self._send_json(400, {"error": "shutdown must not include a body"})
                    return
                self.server.stop_requested = True
                self._send_json(200, {"ok": True})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/ocr":
                self._send_json(404, {"error": "not found"})
                return
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
                self._send_json(400, {"error": "invalid content length"})
                return
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY_BYTES:
                self._send_json(413 if length else 400, {"error": "image body is empty or too large"})
                return
            if self.headers.get_all("Content-Type") != ["application/octet-stream"]:
                self._send_json(415, {"error": "expected screenshot bytes"})
                return
            try:
                fields = parse_qs(parsed.query, strict_parsing=True, max_num_fields=1)
                widths = fields.get("max_width", ["540"])
                if fields.keys() - {"max_width"} or len(widths) != 1 or not re.fullmatch(r"[0-9]{1,4}", widths[0]):
                    raise ValueError
                max_width = int(widths[0])
                if not 0 <= max_width <= MAX_OCR_WIDTH:
                    raise ValueError
            except ValueError:
                self._send_json(400, {"error": "invalid target width"})
                return
            try:
                image = self._read_image(length)
            except TimeoutError:
                self._send_json(408, {"error": "request body timed out"})
                return
            except ValueError:
                self._send_json(400, {"error": "incomplete request body"})
                return
            try:
                res = run_ocr_on_bytes(ocr, image, max_width=max_width)
            except ValueError:
                self._send_json(400, {"error": "invalid or unsupported screenshot"})
            except Exception:
                self._send_json(500, {"error": "OCR failed"})
            else:
                self._send_json(200, res)

    with LocalOCRServer((host, port), Handler) as server:
        ocr = load_warm_ocr(threads=threads)
        token_file = _write_worker_token(server.server_port, token)
        try:
            while not server.stop_requested:
                server.handle_request()
        finally:
            if read_worker_token(server.server_port) == token:
                token_file.unlink(missing_ok=True)


def main() -> int:
    p = argparse.ArgumentParser(description="agb persistent local indra-ocr HTTP worker")
    p.add_argument("--host", choices=[LOOPBACK], default=LOOPBACK)
    p.add_argument("--port", type=int, default=DEFAULT_OCR_PORT)
    p.add_argument("--threads", type=int, default=6)
    args = p.parse_args()
    serve(host=args.host, port=args.port, threads=args.threads)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
