"""Exercise bracket validation, pixel metrics, fusion and the HTTP capture client."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hdr_capture", ROOT / "camera_firmware/hdr_capture.py")
hdr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hdr)


class HdrTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(hdr.parse_levels("-4,-2,0"), [-4, -2, 0])
        for value in ("", "x,0,1", "-6,0,2", "0,0,1", "0,1", "1.5,2,3"):
            with self.assertRaises(argparse.ArgumentTypeError):
                hdr.parse_levels(value)

    def test_colored_highlight_metric(self):
        image = np.array([[[0, 0, 250], [100, 100, 100]]], dtype=np.uint8)
        self.assertEqual(hdr.image_statistics(image, np)["highlight_percent"], 50)

    def test_fusion_and_dimensions(self):
        gradient = np.tile(np.arange(64, dtype=np.uint8), (64, 1)) * 4
        source = np.stack([gradient]*3, axis=2)
        result = hdr.fuse_images([source//4, source//2, source], cv2, np)
        self.assertEqual(result.shape, source.shape)
        self.assertEqual(result.dtype, np.uint8)
        self.assertGreater(int(result.max()) - int(result.min()), 20)
        with self.assertRaises(ValueError):
            hdr.fuse_images([source, source, source[:10]], cv2, np)

    def test_http_bracket_cli(self):
        requested = []

        class Camera(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/status":
                    data = json.dumps({"sensor": "OV3660", "http_ae_override": True,
                                       "width": 64, "height": 64}).encode()
                    self.send_response(200)
                else:
                    level = int(parse_qs(url.query)["ae"][0])
                    requested.append(level)
                    gradient = np.tile(np.arange(64, dtype=np.uint8), (64, 1))
                    image = np.stack([gradient]*3, axis=2) * (level + 5)
                    ok, encoded = cv2.imencode(".jpg", image)
                    assert ok
                    data = encoded.tobytes()
                    self.send_response(200)
                    self.send_header("X-AE-Level", str(level))
                    self.send_header("X-Exposure-Mode", "ae_override")
                    self.send_header("X-Highlight-Percent", "0.0")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        directory = ROOT / "tmp/camera/tests"
        directory.mkdir(parents=True, exist_ok=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Camera)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(dir=directory) as output:
                result = subprocess.run([sys.executable, str(ROOT / "camera_firmware/hdr_capture.py"),
                    "--host", f"127.0.0.1:{server.server_port}", "--out-dir", output],
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(requested, [-4, -2, 0])
                report = json.loads(next(Path(output).glob("*/metadata.json")).read_text())
                self.assertEqual(len(report["frames"]), 3)
                self.assertFalse(report["levels_are_ev"])
                saved = cv2.imread(str(next(Path(output).glob("*/exposure_fused.png"))))
                self.assertEqual(saved.shape, (64, 64, 3))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
