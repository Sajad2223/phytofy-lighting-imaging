"""Camera transport checks: native C++ helpers, supplied receiver, isolated MQTT.

Run from the repository root with the camera virtual environment. Requires clang++
and mosquitto. No real ESP32, lab broker, cloud service or Wi-Fi credentials used.
The byte fixtures resemble JPEG framing; they are not optical test photographs.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
CAMERA = ROOT / "camera_firmware"
TMP = ROOT / "tmp/camera/tests"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "camera_firmware"))
spec = importlib.util.spec_from_file_location("camera_receiver", CAMERA / "capture.py")
receiver_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = receiver_module
spec.loader.exec_module(receiver_module)

NATIVE = r'''
#include "capture_protocol.h"
#include <cassert>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>
using namespace CaptureProtocol;
int main(int argc, char** argv) {
  char id[MAX_REQUEST_ID + 1] = {};
  assert(crc32(reinterpret_cast<const uint8_t*>("123456789"), 9) == 0xCBF43926);
  assert(crc32(nullptr, 0) == 0);
  const std::string good = "get:img2-20261110_a.b";
  assert(!parseCommand(good.data(), good.size() + 1, "get", id)); // Includes NUL.
  assert(parseCommand(good.data(), good.size(), "get", id));
  assert(std::string(id) == "img2-20261110_a.b");
  assert(parseCommand("restart:rst2", 12, "restart", id));
  const ShotSettings defaults{8, 0, 5, 0, -1};
  ShotSettings shot = defaults;
  const std::string configured = "get:tray-2;q=32;ae=-5;warmup=1;balance=0;wb=4";
  assert(!parseGet(configured.data(), configured.size(), id, shot));
  assert(std::string(id) == "tray-2" && shot.quality == 32 && shot.ae == -5 &&
         shot.warmup == 1 && shot.balance == 0 && shot.wb == 4 && shot.explicitAe);
  for (const std::string bad : {"q=7", "q=33", "ae=-6", "ae=6", "warmup=0",
                               "warmup=9", "wb=5", "balance=2", "register=1",
                               "q=12;q=13", "ae=2.0", "ae=--1", "wb=", "ae=999999",
                               "q=12;", "=0", "", "warmup=4;other=0"}) {
    const std::string command = "get:reject;" + bad;
    shot = defaults;
    assert(parseGet(command.data(), command.size(), id, shot));
    assert(std::string(id) == "reject" && shot.quality == 8 && shot.warmup == 5);
  }
  const std::string legacy = "get:usual";
  shot = defaults;
  assert(!parseGet(legacy.data(), legacy.size(), id, shot) && !shot.explicitAe && shot.wb == -1);
  for (const std::string bad : {"get:", "get:x/y", "get:x+y", "get:x y", "get:x#y",
                               "get:x:y", "get:x\n", "GET:x", "restart:x"})
    assert(!parseCommand(bad.data(), bad.size(), "get", id));
  const std::string longest = "get:" + std::string(64, 'x');
  assert(parseCommand(longest.data(), longest.size(), "get", id));
  const std::string tooLong = longest + 'x';
  assert(!parseCommand(tooLong.data(), tooLong.size(), "get", id));
  const uint8_t jpeg[] = {255,216,1,2,3,255,217};
  assert(completeJpeg(jpeg, sizeof(jpeg)));
  assert(!completeJpeg(jpeg, sizeof(jpeg) - 1));
  assert(!completeJpeg(nullptr, 4));
  char small[8];
  assert(!metadata(small, sizeof(small), 2, "id", 10, 4096, 0, 2048, 1536, 0, "OV3660"));
  if (argc == 1) return 0;
  assert(argc == 3);
  std::ifstream input(argv[1], std::ios::binary);
  std::vector<uint8_t> data((std::istreambuf_iterator<char>(input)), {});
  assert(!data.empty());
  std::string command = "get:" + std::string(argv[2]);
  assert(parseCommand(command.data(), command.size(), "get", id));
  char output[768];
  assert(metadata(output, sizeof(output), 2, id, data.size(), 4096,
                  crc32(data.data(), data.size()), 2048, 1536, 0, "OV3660"));
  std::cout << output;
}
'''


class CameraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TMP.mkdir(parents=True, exist_ok=True)
        (TMP / "protocol_test.cpp").write_text(NATIVE)
        subprocess.run(["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=address,undefined", "-I", str(CAMERA / "include"),
                        str(TMP / "protocol_test.cpp"), "-o", str(TMP / "protocol_test")],
                       check=True, cwd=ROOT)
        cls.data = b"\xff\xd8" + bytes(range(256)) * 1024 + b"\xff\xd9"
        cls.fixture = TMP / "transport_fixture.bin"
        cls.fixture.write_bytes(cls.data)

    def metadata(self, request_id="img2-test"):
        output = subprocess.check_output([str(TMP / "protocol_test"),
                                          str(self.fixture), request_id], cwd=ROOT)
        return json.loads(output)

    def receiver(self, port=1883):
        return receiver_module.MqttCameraReceiver(
            cam_id=2, broker="127.0.0.1", port=port, username="", password="",
            keepalive_s=30, connect_timeout_s=5, publish_timeout_s=3,
            min_jpeg_bytes=1024, max_image_bytes=8 * 1024 * 1024,
            require_jpeg_eoi=True, verbose=False)

    def populated_state(self):
        meta = self.metadata()
        state = receiver_module.TransferState(request_id=meta["req_id"], metadata=meta)
        state.chunks = {i: self.data[offset:offset + meta["chunk_size"]]
                        for i, offset in enumerate(range(0, len(self.data), meta["chunk_size"]))}
        state.done = {"req_id": meta["req_id"], "status": "ok",
                      "sent_chunks": meta["chunks"], "expected_chunks": meta["chunks"]}
        return state

    def test_cpp_contract_and_independent_crc(self):
        subprocess.run([str(TMP / "protocol_test")], check=True, cwd=ROOT)
        meta = self.metadata()
        self.assertEqual(meta["crc32"], f"{zlib.crc32(self.data):08X}")
        self.assertEqual((meta["w"], meta["h"], meta["jpeg_quality"]), (2048, 1536, 0))
        self.assertEqual(meta["len"], len(self.data))
        self.assertEqual(meta["chunks"], 65)
        self.assertEqual(meta["chunk_topic_prefix"], "CAM 2/image/img2-test/chunk")

    def test_cpp_metadata_accepted_by_supplied_receiver(self):
        receiver = self.receiver()
        result = receiver._assemble_result(self.populated_state())
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.data, self.data)

    def test_reordered_duplicates_and_unrelated_requests(self):
        receiver = self.receiver()
        full = self.populated_state()
        active = receiver_module.TransferState(request_id=full.request_id)
        receiver._active = active
        receiver._handle_metadata(json.dumps({**full.metadata, "req_id": "old"}).encode())
        receiver._handle_chunk("CAM 2/image/old/chunk/0", b"old")
        self.assertIsNone(active.metadata)
        self.assertFalse(active.chunks)
        prefix = full.metadata["chunk_topic_prefix"]
        # Chunks can arrive before metadata and out of order; duplicates must agree.
        for index in reversed(full.chunks):
            receiver._handle_chunk(f"{prefix}/{index}", full.chunks[index])
        receiver._handle_chunk(f"{prefix}/0", full.chunks[0])
        receiver._handle_metadata(json.dumps(full.metadata).encode())
        receiver._handle_done(json.dumps(full.done).encode())
        self.assertIsNone(active.error)
        self.assertTrue(receiver._assemble_result(active).ok)
        receiver._handle_chunk(f"{prefix}/0", b"different")
        self.assertIn("conflicting duplicate", active.error)

    def test_incomplete_corrupt_and_false_completion(self):
        receiver = self.receiver()
        for kind in ("missing", "corrupt", "short", "false_done", "wrong_id"):
            with self.subTest(kind=kind):
                state = self.populated_state()
                if kind == "missing":
                    del state.chunks[1]
                elif kind == "corrupt":
                    state.chunks[1] = bytes([state.chunks[1][0] ^ 1]) + state.chunks[1][1:]
                elif kind == "short":
                    state.chunks[1] = state.chunks[1][:-1]
                elif kind == "false_done":
                    state.done["sent_chunks"] = 0
                else:
                    state.done["req_id"] = "other"
                self.assertFalse(receiver._assemble_result(state).ok)

    def test_invalid_metadata_is_rejected(self):
        receiver = self.receiver()
        for key, value in (("len", 999999999), ("chunk_size", 0), ("chunks", True),
                           ("crc32", "no-checksum"), ("chunk_topic_prefix", "CAM 9/chunk"),
                           ("req_id", "another"), ("status", "error")):
            with self.subTest(key=key):
                self.assertIsNotNone(receiver._metadata_shape_error(
                    {**self.metadata(), key: value}, "img2-test"))

    def test_failure_response_without_metadata(self):
        receiver = self.receiver()
        active = receiver_module.TransferState(request_id="test")
        receiver._active = active
        receiver._handle_done(b'{"req_id":"test","status":"error","err":"capture_failed"}')
        self.assertIn("capture_failed", active.error)

    def test_per_capture_confirmation(self):
        options = {"q": 12, "ae": -2, "warmup": 3, "wb": 1, "balance": 0}
        self.assertEqual(receiver_module.encode_shot("check", options),
                         "get:check;q=12;ae=-2;warmup=3;wb=1;balance=0")
        with self.assertRaises(ValueError):
            receiver_module.encode_shot("check", {"q": 0})
        meta = {"mqtt_shot_version": 1, "cam_id": 2, "jpeg_quality": 12, "ae_start": -2,
                "last_exposure": {"ae_level": -2}, "warmup_frames": 3,
                "wb_mode": 1, "auto_highlight_balance": False}
        self.assertTrue(receiver_module.confirmed_settings(meta, options, 2))
        for key in ("mqtt_shot_version", "cam_id", "wb_mode", "last_exposure"):
            self.assertFalse(receiver_module.confirmed_settings(
                {k: v for k, v in meta.items() if k != key}, options, 2))

    def test_atomic_output_and_cli_defaults(self):
        target = TMP / "saved" / "image.jpg"
        receiver_module.atomic_write(target, self.data)
        self.assertEqual(target.read_bytes(), self.data)
        self.assertFalse(target.with_suffix(".jpg.tmp").exists())
        self.assertEqual(receiver_module.CONFIG["request_timeout_s"], 90)
        self.assertEqual(Path(receiver_module.CONFIG["out_dir"]), ROOT / "results/camera")
        completed = subprocess.run([sys.executable, str(CAMERA / "capture.py"), "--help"],
                                   check=True, capture_output=True, text=True, cwd=ROOT)
        self.assertIn("--cam-id", completed.stdout)

    def test_actual_mqtt_delivery_discovery_restart_and_capture_cli(self):
        """Use only a temporary loopback broker and a simulated camera publisher."""
        broker = shutil.which("mosquitto") or "/opt/homebrew/sbin/mosquitto"
        if not Path(broker).exists():
            self.skipTest("Install mosquitto to run the loopback integration test")
        with socket.socket() as address:
            address.bind(("127.0.0.1", 0))
            port = address.getsockname()[1]
        configuration = TMP / "mosquitto.conf"
        configuration.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n")
        log = (TMP / "mosquitto.log").open("w")
        process = subprocess.Popen([broker, "-c", str(configuration)], stdout=log, stderr=log, cwd=ROOT)
        fake = receiver_module.create_mqtt_client("camera-protocol-test")
        subscribed = threading.Event()
        failures = []
        observed = []

        def connected(client, userdata, flags, rc, properties=None):
            client.subscribe("CAM 2/get", qos=1)
            client.subscribe("CAM 2/restart", qos=1)

        def on_message(client, userdata, message):
            try:
                action, request_id = message.payload.decode().split(":", 1)
                observed.append(action)
                if action == "restart":
                    client.publish("CAM 2/status", json.dumps({"state": "restarting", "req_id": request_id}))
                    client.publish("CAM 2/status", '{"state":"online"}', retain=True)
                    return
                meta = self.metadata(request_id)
                client.publish("CAM 2/meta", json.dumps(meta))
                # Deliberately reverse delivery to exercise indexed reassembly.
                for index in reversed(range(meta["chunks"])):
                    offset = index * meta["chunk_size"]
                    client.publish(f'{meta["chunk_topic_prefix"]}/{index}',
                                   self.data[offset:offset + meta["chunk_size"]])
                client.publish("CAM 2/done", json.dumps({"req_id": request_id, "status": "ok",
                    "sent_chunks": meta["chunks"], "expected_chunks": meta["chunks"]}))
            except Exception as error:
                failures.append(repr(error))

        fake.on_connect = connected
        fake.on_subscribe = lambda *args: subscribed.set()
        fake.on_message = on_message
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    if time.monotonic() > deadline:
                        self.fail("temporary broker did not start")
                    time.sleep(0.05)
            fake.connect("127.0.0.1", port)
            fake.loop_start()
            self.assertTrue(subscribed.wait(3))
            info = fake.publish("test/pi/ip", '{"ip":"127.0.0.1"}', qos=1, retain=True)
            info.wait_for_publish(timeout=3)
            discovered = receiver_module.discover_local_broker(broker="127.0.0.1", port=port,
                topic="test/pi/ip", username="", password="", timeout_s=3)
            self.assertEqual(discovered, "127.0.0.1")
            with self.receiver(port) as receiver:
                captured = receiver.request_image_once(5)
                self.assertTrue(captured.ok, captured.reason)
                self.assertEqual(captured.data, self.data)
                restarted, reason = receiver.request_restart(5)
                self.assertTrue(restarted, reason)
            output = TMP / "cli-output"
            completed = subprocess.run([sys.executable, str(CAMERA / "capture.py"),
                "--broker", "127.0.0.1", "--port", str(port), "--cam-id", "2",
                "--out-dir", str(output), "--n", "1", "--m", "1", "--request-timeout-s", "5"],
                capture_output=True, text=True, cwd=ROOT, timeout=20,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            self.assertIn("2048x1536", completed.stdout)
            self.assertEqual((output / "latest_CAM2.jpg").read_bytes(), self.data)
            sidecars = list(output.glob("CAM2_*.json"))
            self.assertTrue(sidecars)
            self.assertEqual(json.loads(sidecars[-1].read_text())["sensor"], "OV3660")
            self.assertFalse(failures, failures)
            self.assertIn("get", observed)
            self.assertIn("restart", observed)
        finally:
            fake.disconnect()
            fake.loop_stop()
            process.terminate()
            process.wait(timeout=5)
            log.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
