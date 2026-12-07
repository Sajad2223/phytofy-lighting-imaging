# XIAO ESP32-S3 Sense — requested photographs over MQTT

This is a separate PlatformIO project for the camera. Open **camera_firmware/**
in PlatformIO; its environment is **xiao_camera**. Run the commands below from
the parent project folder, `Experiment with Dr. Adelberg`.

## Refined request

Create a simple PlatformIO Arduino C++ program for my Seeed Studio XIAO ESP32-S3
Sense. Follow the supplied Python receiver's `CAM <id>` naming, cloud discovery
of the local Raspberry Pi broker, and request-based image transfer. Detect the
sensor, use its maximum native JPEG resolution with configurable compression and
PSRAM, and support status, reconnection and restart requests. Deliver the firmware,
a compatible capture client, setup instructions, and software verification while
clearly identifying hardware checks that still need to be performed.

## What was carried over

Your supplied C++ project selects `esp32cam` and AI-Thinker pins. This XIAO project
uses `seeed_xiao_esp32s3` and the verified XIAO Sense camera connections. The supplied
`Cam (1).py` is the reference for MQTT behavior: `CAM 2/get`, request IDs, indexed
binary chunks, metadata, CRC32, completion and restart status.

Copy **Cam.py** to the Raspberry Pi. It runs as a standalone file and defaults to
the Pi's broker at `127.0.0.1:1883`, CAM 2 and a 90-second timeout. In the project
it writes to `results/camera/`. When copied alone, it writes to `captures/` beside
the script. Pass `--out-dir` to choose another destination. The project entry
point `capture.py` uses the same implementation and defaults to broker discovery.

The older `ESP32S3/<id>/cmd/snapshot` topics from the C++ attachment are not used
by this firmware. The space in **`CAM 2`** is intentional.

## Capture settings from Python over MQTT

On the Pi, run each example from the directory containing the updated `Cam.py`.
Edit the values in its `CONFIG` dictionary for repeated runs, or override them
on the command line. Upload the matching firmware once using **PlatformIO → Project
Tasks → xiao_camera → General → Upload**. Subsequent Python settings take effect
on the next request. From the Mac, add `--broker auto` to these commands.

```sh
python3 Cam.py --status
python3 Cam.py --quality 12 --exposure -2 --warmup 4 --white-balance daylight --label tray-A
python3 Cam.py --quality 10 --highlight-balance --label tray-B
python3 Cam.py --hdr --quality 12 --warmup 4 --white-balance daylight --label tray-A
```

| Python option | Effect on CAM 2 |
| --- | --- |
| `--quality 8..32` | JPEG compression setting. 8 gives the highest quality allowed over MQTT. |
| `--exposure -5..5` | Auto-exposure brightness target. Lower values darken the image. The sensor still chooses shutter time and gain. |
| `--warmup 1..8` | Number of frames discarded **per exposure attempt**. At least one clears the queued frame. |
| `--highlight-balance` / `--no-highlight-balance` | Enable or disable highlight-based exposure retries for this shot. At most five attempts. An explicit exposure uses a single target unless balancing is explicitly enabled. |
| `--white-balance auto/daylight/cloudy/office/home` | Select automatic color balance or a driver preset. Use one documented preset and include a reference card when comparing leaf colors. |
| `--hdr` / `--no-hdr` | Request three JPEGs sequentially at AE targets −4, −2 and 0 and fuse on the Pi, or request a single JPEG. Keep camera, leaves and illumination still. |
| `--label TEXT` | Record the treatment, tray or reference identifier on the Pi. |
| `--status` | Save the latest broker-advertised status to `latest_CAM2_status.json`. This may be a retained message. Look for `mqtt_shot_version: 1`. |

The existing Pi Python environment needs `paho-mqtt`. HDR also needs
`cv2` and `numpy` in that same environment. On Raspberry Pi OS using the
system Python these are available through `python3-opencv` and `python3-numpy`.
Keep all three original HDR JPEGs for analysis. The fused PNG serves as a
display image. A color reference in the same lighting makes it possible to
check variation between imaging sessions. [PlantCV image normalization](https://docs.plantcv.org/en/stable/analysis_approach/).

**How to interpret a saved capture.** Each original JPEG has a JSON file with the
request ID, treatment label, requested and camera-confirmed settings, image size,
CRC32, camera timestamp when synchronized, and receiver UTC time. `ae_start` is
the requested starting target, while `last_exposure.ae_level` is the target used
for the delivered JPEG. `warmup_frames` is the setting and `warmup_discarded`
is the measured total. `capture_ms` includes camera preparation, capture and
metering. For HDR, one new folder contains the three JPEG/JSON pairs, the PNG,
and a JSON file listing its source frames. A partial capture preserves the
originals already received. Each configured capture or bracket member gets one
attempt. A plain legacy request retains its original retry/restart behavior.

**Diagnostics.** Failed attempts append a UTC record to `errors.jsonl` in the
output directory. A camera rejection includes the request ID, error code and
stage. A capture or transfer failure can also report elapsed capture time,
actual warm-ups and sent/expected chunks. A receiver timeout or CRC error
is recorded with its own reason. If communication drops before the error can
be delivered, the next camera status can include its most recent MQTT capture
or transfer failure since boot (`last_mqtt_error`). Use `--status` to save it.

**Wire format.** On the local broker, publish a non-retained QoS 1 command to
`CAM 2/get`. Example payload: `get:trial-7;q=12;ae=-2;warmup=4;balance=0;wb=1`.
Each field is optional. WB codes 0–4 follow the order in the table above.
A plain `get:trial-7` uses firmware defaults. Valid commands fit a single
MQTT event of at most 192 bytes and have a unique ID of 1–64 letters, digits,
dots, hyphens or underscores. The camera validates the complete set before
applying it, accepts one active request and ignores retained replays. A
recognized ID with an invalid option gets a failure on `CAM 2/done`.
It restores the default settings after capture, including after a partial
setting failure. A restore error marks the camera unavailable until restart.
The callback queues work for the camera loop. No per-request settings are
written to flash. Driver reference: [Espressif OV5640 controls](https://github.com/espressif/esp32-camera/blob/v2.0.4/sensors/ov5640.c).

## Files and settings

| File | Purpose |
| --- | --- |
| `platformio.ini` | XIAO target, pinned toolchain/library and USB Serial Monitor settings |
| `src/main.cpp` | Camera, Wi-Fi, MQTT, browser snapshot and main workflow |
| `include/config.h` | Camera number, broker discovery, image and transfer settings |
| `include/secrets.h` | Private Wi-Fi and optional broker credentials |
| `include/secrets.example.h` | Template for another installation |
| `include/capture_protocol.h` | Request validation, CRC32 and receiver-compatible metadata |
| `Cam.py` | Standalone Pi receiver, settings, error log and optional MQTT HDR |
| `capture.py` | Compatibility entry point for the workspace |
| `requirements.txt` | Pinned Python MQTT dependency |
| `../tests/test_camera.py` | Transport tests, including an isolated local MQTT broker |

Private `secrets.h` files and provisioned firmware are excluded from this repository. Copy `include/secrets.example.h` to `include/secrets.h` and fill in the credentials for your local installation. Configure broker credentials only if your broker requires them. Keep the populated header out of Git.

Set `CAMERA_ID` in `include/config.h` before uploading each board:

```cpp
constexpr unsigned CAMERA_ID = 2;
```

Use that same number in Python, for example `--cam-id 2`. For another camera use
3, 4, etc. Do not power two devices with the same camera ID: both would receive
the same requests. Each MQTT connection also has a MAC-based client ID, but that
does not replace distinct camera topic numbers. IDs are compiled into the firmware
and survive restart. Camera IDs and LED fixture IDs are independent.

## Local and cloud MQTT

```mermaid
flowchart LR
  PiService[Existing Pi address publisher] -->|Retained Pi LAN IP| Cloud[Cloud discovery topic]
  Cloud -->|Broker address| Camera[XIAO camera]
  Cloud -->|Broker address when using auto| Python[Python receiver]
  Python -->|get and restart requests| Local[Pi local MQTT broker]
  Local -->|Requests| Camera
  Camera -->|Metadata, JPEG chunks, done, status| Local
  Local -->|Image messages| Python
```

Defaults copied from your Python reference:

| Setting | Value |
| --- | --- |
| Cloud broker | `broker.hivemq.com:1883` |
| Cloud discovery topic | `raspi/greenhouse1/pi1/ip` |
| Discovery payload | Plain IPv4, or JSON such as `{"ip":"PI_LAN_IP"}` with a real address |
| Local MQTT port | `1883` |
| Default camera name | `CAM 2` |

Your existing Pi service must publish its **LAN address as a retained message**
on that topic. This firmware subscribes to the topic and follows address changes;
it does not publish images to the cloud. The cloud address announcement is not
an Internet relay: the camera and Python computer still need network access to
the Pi's local broker. `127.0.0.1` is only valid for the Python receiver when it
runs on the Pi itself; it is not the Pi's address from the camera.

For a fixed local broker, put its real LAN IP or hostname in `LOCAL_BROKER` in
`include/config.h`. The firmware then does not connect to the cloud. Give Python
the same address with `--broker PI_LAN_IP`. This also avoids dependence on the
availability and authenticity of a public discovery topic.

The implementation follows your existing plaintext MQTT setup on port 1883;
TLS is not configured. The cloud topic is public, and the optional HTTP snapshot
server has no login. Use the existing controlled lab network and broker access
settings; set `ENABLE_HTTP = false` if the browser endpoint is unnecessary.

## Image quality

CAM 2 currently reports **OV5640**. Startup reads the sensor ID and selects the
largest preset available for it in the pinned driver. See the [Espressif camera driver](https://github.com/espressif/esp32-camera#supported-sensor).

| Detected sensor | Default capture size |
| --- | --- |
| OV3660 — previous sensor | **2048 × 1536** |
| OV2640 | 1600 × 1200 |
| OV5640 | 2560 × 1920 |

Defaults use JPEG quality **8**, verified on your physical OV3660,
PSRAM, one frame buffer and no digital upscaling. Quality runs from 0 to 63 with
lower values meaning higher JPEG quality, not a percentage. Sensor JPEG bytes are
transferred directly; Python does not resize or recompress them.

The initial quality-0 configuration failed to capture on your board, including
through HTTP, before MQTT transmission. Changing to quality 8 produced complete
2048 × 1536 JPEGs through both HTTP and your Pi's MQTT broker. The pinned driver
limits the JPEG frame buffer independently of total free PSRAM, so 8 MB of PSRAM
does not guarantee that an extremely large JPEG will fit. Buffer overflow is a
likely explanation for the original failure; the old generic error did not prove
the exact driver failure. See the [driver's buffer allocation](https://github.com/espressif/esp32-camera/blob/v2.0.4/driver/cam_hal.c).

Keep quality 8 as the working baseline. If a more detailed/noisy scene causes
`FB-OVF`, `NO-EOI` or capture errors, try 10 or 12 while retaining native resolution.
Only try lower values such as 6 or 4 after reliable captures work; check repeated
images in the intended lighting. The program reports failure rather than silently
changing quality. JPEG compression alone does not establish focus or exposure.

White balance, gain and exposure are automatic by default; brightness, contrast and
saturation use neutral settings. Five discarded frames allow the exposure to
settle and remove a queued image from before the request. Adjust `WARMUP_FRAMES`
and `FRAME_SETTLE_MS` after testing lighting changes. `VFLIP` and `HMIRROR` correct
orientation without modifying the received image afterward.

The OV3660 is fixed-focus. Check sharpness at the actual plant distance, illumination,
motion, lens cleanliness and enclosure clearance. This firmware also selects an
OV5640's largest available preset if detected, but it does **not** load an OV5640 autofocus
extension; an autofocus replacement needs its matching lens support. See
[Seeed's camera guidance](https://wiki.seeedstudio.com/xiao_esp32s3_camera_usage/).

For experiment photographs, keep camera position and illumination consistent.
Automatic white balance/exposure can vary between spectra and do not provide
calibrated plant-color measurements. The JSON sidecar records resolution, sensor,
JPEG setting, checksum, request ID and retrieval time. `captured_unix_s` is null
until NTP has supplied a clock; it is the approximate time the frame was retrieved,
not a synchronized exposure timestamp.

## OV3660 still-image profile for 10–20 inches

The November 11 firmware adds a configurable OV3660-only profile. These are
conservative **proposed starting settings**, not optically calibrated values:

| Control in `include/config.h` | Default | Purpose / tradeoff |
| --- | --- | --- |
| `OV3660_TUNING` | `true` | Apply this profile only when the detected PID is OV3660 |
| `OV3660_SHARPNESS` | `1` | Controlled edge enhancement; excessive sharpening can create halos |
| `OV3660_DENOISE` | `2` | Light smoothing; increasing it can erase fine leaf texture |
| `OV3660_PIXEL_CORRECTION` | `true` | Explicitly enable black/white defect-pixel correction |
| `OV3660_LENS_CORRECTION` | `true` | Enable the driver's existing lens-shading correction; not autofocus |
| `AE_START_LEVEL` | `0` | Neutral auto-exposure target; try -1 for clipped bright areas |
| `OV3660_WB_MODE` | `0` | Automatic white balance; 1 sunny, 2 cloudy, 3 office, 4 home presets |
| `WARMUP_FRAMES` | `5` | More exposure/WB settling before saving the requested frame |

Brightness, contrast and saturation remain neutral; automatic gain/exposure stay
enabled. Keep native 2048 × 1536 output and the working JPEG quality 8. Correction
functions may already be enabled by driver defaults; making their settings explicit
does not imply every function is a new improvement. The driver supports sharpness
-3..3, denoise 0..8 and exposure target -5..5; compile-time checks reject invalid
settings. These operations use the
[Espressif OV3660 implementation](https://github.com/espressif/esp32-camera/blob/v2.0.4/sensors/ov3660.c).

After upload, look for `ov3660_tuning_applied: true` and the `imaging` object in
`/status` and MQTT image metadata. The bundled Python client preserves this in the
image's JSON sidecar. Settings are marked applied only if every sensor operation
succeeds; otherwise `ov3660_tuning_failed` explains the initialization failure.
No Raspberry Pi receiver change is required for transfer compatibility.

To compare at your intended lens-to-leaf distance:

1. Mount the camera steadily, approximately perpendicular to a leaf and printed
   fine-text target at the same depth. Include a neutral gray/white reference.
2. Capture at **10, 15 and 20 inches** (approximately 25, 38 and 51 cm), keeping
   illumination consistent. Inspect the original JPEG at 100% rather than a
   browser-scaled preview. Check center and corner text/leaf veins for optical blur.
3. At the selected distance, compare three captures with `OV3660_TUNING=false`
   against three with it true, rebuilding/uploading after changing the flag.
   Leave other settings, framing and lighting unchanged during this comparison.
   Check fine detail, edge halos, noise in flat areas, highlight clipping and the
   neutral reference; retain the settings that actually improve those images.
4. If noise remains, improve consistent illumination before increasing smoothing.
   If highlights clip, try exposure target -1. Change only one control at a time.
   A named WB preset is not a spectral calibration for custom grow-light mixtures;
   use the same documented illumination/reference for color comparisons.

The earlier test photograph had an out-of-focus nearby foreground. Software cannot
restore optical detail lost there. This fixed-focus assembly has no software
autofocus or configurable focus distance. Test the actual lens at these distances;
do not force a glued lens barrel or assume digital sharpening fixes focus. Changing
spectral treatments changes recorded color; auto WB alone cannot make those images
equivalent color measurements.

To restore the previous sensor configuration, set `OV3660_TUNING=false` and
`AUTO_HIGHLIGHT_BALANCE=false`; set
`WARMUP_FRAMES=3` as well for the exact previous capture timing. The new profile
compiled and passed software checks, but was **not uploaded or visually validated**
on November 11 because the camera was unavailable over USB and its last IP.
It was subsequently uploaded and capture-tested on November 19.

## Automatic highlight balancing and optional HDR-style photographs

The November 19 exposure update checks each requested image before sending it.
When enabled, MQTT and HTTP snapshots use the following procedure on OV5640 and OV3660. The current compiled default is off; request `--highlight-balance` to enable it for one MQTT capture:

1. Apply the starting AE target (`AE_START_LEVEL=0`) and discard settling frames.
2. Decode the JPEG at 1/8 size, counting pixels with **any** RGB channel at least
   250/255. This detects colored clipping as well as nearly white highlights.
3. If more than 1% of the whole preview is near clipping, lower the AE target by
   one and capture again. Stop when the target is met or AE reaches -4.
4. Deliver the final original-resolution JPEG, then restore the starting target
   for the next request. No resizing or tone mapping is applied to that JPEG.

Settings are in `include/config.h`: `AUTO_HIGHLIGHT_BALANCE`,
`MIN_AUTO_AE_LEVEL`, `HIGHLIGHT_THRESHOLD`, `MAX_HIGHLIGHT_PERCENT`.
This is bounded highlight protection, **not HDR**, and does not guarantee that
all bright areas disappear. The scaled preview is an approximate JPEG metric,
not a raw sensor saturation measurement. Shadows can get darker. A bright lamp
or white background may dominate whole-frame metering; frame the plants tightly
and keep direct light sources out of view. Do not change experiment lamp levels
just to improve a photograph. Check for lens film/dirt and glare physically.

Status and MQTT metadata include `last_exposure` (mode, AE level, attempts,
near-clipping percentage, and `target_met`). `imaging.ae_level` is the configured
starting target; `last_exposure.ae_level` describes the last capture. A false
`target_met` at the AE floor is an explicit limit, not a successful correction.
Allow up to 90 seconds in the Python receiver; several settling/capture cycles
add latency. Set `AUTO_HIGHLIGHT_BALANCE=false` to restore single-capture behavior.

For a stationary scene, use the optional Python exposure-fusion command on the
Pi or computer that can reach the camera:

```bash
python3 -m pip install -r camera_firmware/requirements-hdr.txt
python3 camera_firmware/hdr_capture.py --host 10.121.27.191
# Optional wider bracket; these are AE target levels, NOT exposure stops:
python3 camera_firmware/hdr_capture.py --host 10.121.27.191 --levels=-5,-3,0
```

Outputs go into a new timestamped folder under `results/camera/hdr/`: original
JPEGs, `metadata.json`, and `exposure_fused.png`. The existing MQTT receiver has
no new dependencies. The script uses `/jpg?ae=-4`, `/jpg?ae=-2`, `/jpg?ae=0` to
temporarily bypass balancing for each bracket member. Each response confirms
the applied target in `X-AE-Level`; malformed targets return HTTP 400, and an
unready/unsupported sensor returns 409. Each request restores the default target,
including failure paths, so it does not leave later MQTT captures at a manual target.

This merges differently exposed JPEGs using OpenCV Mertens exposure fusion;
it is **not calibrated radiometric HDR**. AE levels are the driver's target
indices, not known exposure times or EV offsets. Auto gain and white balance
remain active. Mount the camera, keep leaves still, and avoid concurrent capture
clients during a bracket. There is no motion alignment/deghosting; movement and
changing lighting/color balance can create artifacts. Bright regions clipped in
every source frame cannot be reconstructed. Use the original JPEGs and metadata
for analysis; fused images change local brightness and color relationships.

References: [Espressif OV3660 AE controls](https://github.com/espressif/esp32-camera/blob/v2.0.4/sensors/ov3660.c),
[Espressif scaled JPEG decoder](https://github.com/espressif/esp32-camera/blob/v2.0.4/conversions/esp_jpg_decode.c),
[OpenCV MergeMertens](https://docs.opencv.org/4.x/d7/dd6/classcv_1_1MergeMertens.html).

Check the optional client with `python3 tests/test_hdr.py` after installing its
dependencies. These software tests do not establish optical or color accuracy.

## Current CAM 2 hardware

The XIAO ESP32-S3 Sense reads the attached sensor ID at startup. With the OV5640,
the pinned driver's QSXGA preset produces **2560 × 1920**. This sensor uses its
driver defaults for sharpening and denoising. Automatic highlight balancing,
HTTP exposure brackets and the existing Pi MQTT receiver work through the same
capture commands. The status flag `ov3660_tuning_applied` is false on this sensor.

## Compile and upload

1. Open `camera_firmware/` in VS Code with the PlatformIO extension. Use the
   **xiao_camera** environment and connect the **XIAO's USB-C port** with a data
   cable. Select its port, rather than the separate LED controller's port.
2. Check `CAMERA_ID`, Wi-Fi settings and broker mode. The attached camera expansion
   board and antenna should be seated correctly. No external camera jumper wires
   are required.
3. Close any open Serial Monitor. In VS Code choose **PlatformIO → Project Tasks → xiao_camera → General → Upload**. Open **Monitor** at 115200 afterward and look for the sensor name and Wi-Fi IP. Open that IP in a browser and choose **Take photo**. For a terminal upload, run these commands from the parent project folder:

```sh
pio run -d camera_firmware -e xiao_camera
pio device list
pio run -d camera_firmware -e xiao_camera -t upload --upload-port /dev/cu.usbmodemYOUR_CAMERA
pio device monitor --port /dev/cu.usbmodemYOUR_CAMERA --baud 115200
```

Replace the example port with the XIAO port shown by `pio device list`. If `pio`
is unavailable in your regular terminal, use PlatformIO's terminal or replace
`pio` with `~/.platformio/penv/bin/pio` on this Mac. USB enumeration may change the
port after entering the bootloader.

The configuration pins PlatformIO Espressif32 6.12.0 / Arduino-ESP32 2.0.17 and
ArduinoJson 6.21.5. Camera, Wi-Fi, HTTP, FreeRTOS and ESP-MQTT come with the ESP32
framework; no separate MQTT Arduino library is required. ESP-MQTT provides the
retained-message flag so stale retained capture/restart commands can be ignored.

If the board will not enter upload mode, hold **BOOT**, connect USB, then release
BOOT and select the bootloader port. After upload, press Reset if needed. This is
the [Seeed bootloader procedure](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/#bootloader-mode).
Do not change the board to `esp32cam` to solve an upload problem.

Expected Serial output includes the sensor, dimensions, JPEG setting, PSRAM size,
camera IP and discovered Pi broker. Missing PSRAM or an unknown sensor produces
an explicit error instead of a smaller fallback image. USB Serial Monitor is
optional after upload; the camera runs without it.

## Take a photograph

All commands here run from the parent project folder. Install Python 3.10+ and
the one Python dependency in a local environment:

```sh
python3 -m venv tmp/camera/venv
tmp/camera/venv/bin/python -m pip install -r camera_firmware/requirements.txt
tmp/camera/venv/bin/python camera_firmware/capture.py --cam-id 2 --broker auto
```

Or specify the Pi directly:

```sh
tmp/camera/venv/bin/python camera_firmware/capture.py --cam-id 2 --broker PI_LAN_IP
```

On the Pi itself, use `--broker 127.0.0.1`. Images and matching JSON files appear
in `results/camera/`; `latest_CAM2.jpg` is intentionally replaced with each success.
Timestamped photographs are kept. Use `--out-dir` for another results subfolder.
The receiver gives large native-resolution captures up to 90 seconds and validates
request identity, chunk count/length, CRC32 and JPEG boundary markers. It retries
according to your existing N/restart/M sequence, with new request IDs.

Your original `Cam (1).py` also understands these messages. Increase its original
10-second timeout, for example with `--request-timeout-s 90`, for full-size images.
The checksum establishes transfer integrity; it does not establish focus or correct
exposure. Open the saved photograph and inspect it at 100% magnification.

For a quick local test without MQTT, visit `http://CAMERA_IP/` and click **Take
photo**. `/jpg` returns one full JPEG; `/status` reports camera/network settings.
Use the IP printed by this XIAO, not the LED controller's IP. HTTP capture works
even when MQTT discovery has not succeeded. Avoid simultaneous capture clients.

On the tested board, the camera IP is `10.121.27.251` and the local Pi broker is
`172.27.54.97`; these addresses can change. Your existing Pi `Cam.py` works with
this firmware. Give its full-resolution requests a longer timeout:

```sh
/usr/bin/python /home/raspberry/Documents/Clemson-Greenhouse/Cam.py --request-timeout-s 90
```

Its Paho callback deprecation warning is unrelated to capture failure; its current
callbacks still work. A `restarting` status followed by `RTC_SW_CPU_RST` is expected
when that script requests a restart after failed attempts.

## MQTT messages

| Topic for camera 2 | Payload / behavior |
| --- | --- |
| `CAM 2/get` | Non-retained `get:REQUEST_ID` |
| `CAM 2/restart` | Non-retained `restart:REQUEST_ID` |
| `CAM 2/meta` | JSON: `status=ready`, `req_id`, `len`, `chunk_size`, `chunks`, hexadecimal `crc32`, `chunk_topic_prefix`, `w`, `h`, sensor/settings/time |
| `CAM 2/image/REQUEST_ID/chunk/0` etc. | Raw JPEG byte segments, indexed from zero |
| `CAM 2/done` | JSON: same `req_id`, `status=ok` or `error`, `sent_chunks`, `expected_chunks`, optional `err` |
| `CAM 2/status` | Retained `online` status with settings; `restarting` with request ID; broker last-will `offline` |

Request IDs are 1–64 letters/digits, `_`, `-` or `.`. Accepted recent IDs are
deduplicated in RAM; duplicate QoS 1 delivery does not request another photograph.
Busy requests fail explicitly. Restart can be disabled in `config.h`. Restarting
does not need camera recommissioning; the number and network settings are compiled
in. Image messages are never retained. Chunks use QoS 0 to bound memory use, so a
missing chunk fails the receiver's check and requires a new full-image request.
`done=ok` means all publish calls succeeded, not that the receiver saved the image.
One camera operation runs at a time; there is no continuous stream or schedule.

## Troubleshooting and verification

| Symptom | Check |
| --- | --- |
| No USB port | Data-capable cable, XIAO bootloader mode, correct port |
| `psram_not_found` | Correct XIAO target with `qio_opi` memory; inspect Serial boot messages |
| Camera initialization failure | Expansion board/ribbon seating with power disconnected; expected sensor ID and XIAO pins |
| `camera_ready=false` | Read `camera_error` through HTTP/status or Serial |
| No Pi broker discovered | Existing Pi retained-IP publisher/topic, Internet access, or configure `LOCAL_BROKER` directly |
| Local MQTT never connects | Pi broker LAN listener, credentials, correct IP/port and Wi-Fi client isolation |
| No response for a camera | Matching `CAMERA_ID`/`--cam-id`, exact topic space, no duplicate camera ID |
| Truncated/missing/CRC-failed image | Capture timeout, Wi-Fi, broker limits; the receiver rejects incomplete data |
| JPEG overflow or repeated capture failure | Use the tested quality 8 baseline; try 10 or 12 for larger/noisier scenes |
| Blurred, dark or clipped image | Actual focus distance and lighting; lowest JPEG compression cannot fix an optical problem |

The XIAO internal camera pins used here match the
[official Arduino-ESP32 camera map](https://github.com/espressif/arduino-esp32/blob/master/libraries/ESP32/examples/Camera/CameraWebServer/camera_pins.h):
XCLK 10, SCCB SDA/SCL 40/39, D0–D7 15/17/18/16/14/12/11/48,
VSYNC 38, HREF 47, PCLK 13, PWDN/RESET unused. The
[PlatformIO board definition](https://docs.platformio.org/en/latest/boards/espressif32/seeed_xiao_esp32s3.html)
selects the correct ESP32-S3 target. MQTT behavior uses the
[ESP-MQTT API bundled with ESP-IDF 4.4](https://docs.espressif.com/projects/esp-idf/en/v4.4.7/esp32s3/api-reference/protocols/mqtt.html).

Software checks:

```sh
PYTHONDONTWRITEBYTECODE=1 tmp/camera/venv/bin/python tests/test_camera.py
```

The tests compile the actual C++ wire helpers with sanitizers, validate them against
Python's CRC32 and your receiver, check corrupt/missing/stale/duplicate data, and
exercise discovery, capture, restart status and saved output through an isolated
loopback Mosquitto broker. Install `mosquitto` and `clang++` to run that integration
check; it is skipped explicitly if Mosquitto is absent. Test byte fixtures and
logs stay under `tmp/camera/`; they are not real photographs.

On 2026-11-10 the corrected quality-8 firmware was uploaded to the XIAO whose USB
MAC matched the camera status. Real 2048 × 1536 photographs succeeded through HTTP
and the Pi MQTT broker, with Python validating chunk count, length and CRC32.
Diagnostic photographs and metadata are in `results/camera/diagnostics/` in the
parent project. This establishes capture/transfer for the tested scene; focus,
exposure, repeated captures and recovery under the actual plant conditions still
need checking.

The firmware now prints `[CAPTURE]` progress/failures and routes driver diagnostics
to USB Serial. `/status` includes `last_capture_error`, `last_capture_stage`,
`last_capture_elapsed_ms` and `last_frame_bytes`. Errors distinguish
`warmup_frame_timeout`, `snapshot_frame_timeout`, `empty_or_short_jpeg`,
`jpeg_missing_start`, `jpeg_missing_end`, `unexpected_pixel_format` and
`frame_size_mismatch`, replacing the old ambiguous capture error. The Python
receiver displays these specific errors without needing a code change.
