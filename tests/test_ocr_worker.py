"""Tests for the protected local OCR protocol; no OCR model or Android device required."""

from __future__ import annotations

import os
import stat
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agb import ocr, ocr_server


class OCRWorkerTests(unittest.TestCase):
    def test_loopback_only(self):
        with patch.object(ocr_server, "load_warm_ocr") as load:
            with self.assertRaisesRegex(ValueError, "127.0.0.1"):
                ocr_server.serve(host="localhost")
        load.assert_not_called()

    def test_screenshot_headers(self):
        png = bytes.fromhex("89504e470d0a1a0a0000000d494844520000078000000438080200000000000000")
        jpeg = bytes.fromhex("ffd8ffc0000b080438078001011100")
        for image in (png, jpeg):
            with self.subTest(image=image[:2]):
                self.assertEqual(ocr_server._screen_dimensions(image), (1920, 1080))
        ocr_server._validate_dimensions(1920, 1080)
        with self.assertRaises(ValueError):
            ocr_server._validate_dimensions(0, 1080)

    def test_worker_round_trip(self):
        with TemporaryDirectory() as temp:
            worker = threading.Thread(target=ocr_server.serve, kwargs={"port": 0}, daemon=True)
            expected = {"lines": [{"text": "test screen", "conf": 0.9, "box": [10, 100, 100, 150]}]}
            with (
                patch.object(ocr_server.Path, "home", return_value=Path(temp)),
                patch.dict(os.environ, {"LOCALAPPDATA": temp}),
                patch.object(ocr_server, "load_warm_ocr"),
                patch.object(ocr_server, "run_ocr_on_bytes", return_value=expected) as recognize,
            ):
                worker.start()
                token_path = None
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    token_path = next((Path(temp) / ".agb-ocr").glob("*.token"), None)
                    if token_path is not None:
                        break
                    time.sleep(0.02)
                self.assertIsNotNone(token_path, "worker did not start")
                port = int(token_path.stem)
                try:
                    if os.name != "nt":
                        self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
                        self.assertEqual(stat.S_IMODE(token_path.parent.stat().st_mode), 0o700)
                    self.assertTrue(ocr.ping_ocr_server(port)[0])
                    with patch.object(ocr, "ensure_ocr_server", return_value=port):
                        result = ocr._run_via_warm_server(
                            b"stub image", serial="test", package="test.app", min_conf=0.55,
                            include_all=False, max_elements=20,
                        )
                    self.assertIsNotNone(result)
                    self.assertEqual([item.text for item in result.elements], ["test screen"])
                    self.assertEqual(recognize.call_args.args[1], b"stub image")
                finally:
                    stopped = ocr.stop_ocr_server(port)
                    worker.join(timeout=3)
                self.assertTrue(stopped)
                self.assertFalse(worker.is_alive())
                self.assertFalse(token_path.exists())
                self.assertFalse(ocr.ping_ocr_server(port)[0])


if __name__ == "__main__":
    unittest.main()
