#pragma once
#include <stdint.h>
#include "esp_camera.h"

namespace Config {
// Match capture.py --cam-id. Each powered camera must have a different ID.
constexpr unsigned CAMERA_ID = 2;

// Empty = get the Pi's IPv4 address from the cloud topic below.
// Or enter the Pi's LAN IP/hostname here to work without cloud discovery.
constexpr char LOCAL_BROKER[] = "";
constexpr uint16_t LOCAL_PORT = 1883;
constexpr char CLOUD_BROKER[] = "broker.hivemq.com";
constexpr uint16_t CLOUD_PORT = 1883;
constexpr char DISCOVERY_TOPIC[] = "raspi/greenhouse1/pi1/ip";

// FRAMESIZE_INVALID means the detected sensor's maximum native resolution.
// OV3660: QXGA 2048x1536; OV2640: UXGA 1600x1200; OV5640: QSXGA 2560x1920 in the pinned driver.
constexpr framesize_t FRAME_SIZE = FRAMESIZE_INVALID;
constexpr int JPEG_QUALITY = 8;  // 0..63: lower = less compression, NOT percent.
// Quality 0 failed on the actual OV3660 at QXGA. Start at 8; tune only after capture works.
constexpr int XCLK_HZ = 20000000;
constexpr bool VFLIP = false;
constexpr bool HMIRROR = false;
// Conservative starting profile for OV3660 stills at 10–20 inches (25–51 cm).
// Optical focus and lighting must be checked at the actual leaf plane.
constexpr bool OV3660_TUNING = true;  // false restores the previous sensor defaults.
constexpr int OV3660_SHARPNESS = 1;   // Driver range -3..3; avoid aggressive edge halos.
constexpr int OV3660_DENOISE = 2;     // 0 disables, 1..8 increases smoothing.
constexpr int AE_START_LEVEL = 0;    // -5..5 auto-exposure target; try -1 if highlights clip.
// Meter a reduced JPEG before delivery; lower the AE target only when needed.
constexpr bool AUTO_HIGHLIGHT_BALANCE = false;
constexpr int MIN_AUTO_AE_LEVEL = -4;  // Stop here even if lamps/reflections still clip.
constexpr unsigned HIGHLIGHT_THRESHOLD = 250;  // Any RGB channel, out of 255.
constexpr float MAX_HIGHLIGHT_PERCENT = 1.0f;  // Whole-frame near-clipping target.
constexpr int OV3660_WB_MODE = 0;     // 0 auto, 1 sunny, 2 cloudy, 3 office, 4 home.
constexpr bool OV3660_PIXEL_CORRECTION = true;
constexpr bool OV3660_LENS_CORRECTION = true;
constexpr unsigned WARMUP_FRAMES = 5;  // Discard queued/settling frames per request.
constexpr unsigned FRAME_SETTLE_MS = 150;
constexpr size_t CHUNK_BYTES = 4096;
constexpr unsigned CHUNK_PAUSE_MS = 2;
constexpr uint32_t TRANSFER_TIMEOUT_MS = 60000;
constexpr uint32_t STATUS_INTERVAL_MS = 60000;
constexpr uint32_t WIFI_RETRY_MS = 15000;
constexpr bool ENABLE_HTTP = true;  // Browser button, /jpg and /status on port 80.
constexpr bool ALLOW_REMOTE_RESTART = true;
constexpr char NTP_SERVER[] = "pool.ntp.org";

static_assert(CAMERA_ID > 0 && CAMERA_ID <= 9999, "Choose camera ID 1..9999");
static_assert(JPEG_QUALITY >= 0 && JPEG_QUALITY <= 63, "JPEG quality must be 0..63");
static_assert(CHUNK_BYTES >= 256 && CHUNK_BYTES <= 16384, "Chunk size must be 256..16384");
static_assert(WARMUP_FRAMES >= 1 && WARMUP_FRAMES <= 8, "Discard 1..8 frames");
static_assert(OV3660_SHARPNESS >= -3 && OV3660_SHARPNESS <= 3, "OV3660 sharpness: -3..3");
static_assert(OV3660_DENOISE >= 0 && OV3660_DENOISE <= 8, "OV3660 denoise: 0..8");
static_assert(AE_START_LEVEL >= -5 && AE_START_LEVEL <= 5, "OV3660/OV5640 exposure target: -5..5");
static_assert(MIN_AUTO_AE_LEVEL >= -5 && MIN_AUTO_AE_LEVEL <= AE_START_LEVEL,
              "Automatic AE floor must be -5..configured AE level");
static_assert(HIGHLIGHT_THRESHOLD > 0 && HIGHLIGHT_THRESHOLD <= 255, "RGB threshold: 1..255");
static_assert(MAX_HIGHLIGHT_PERCENT >= 0 && MAX_HIGHLIGHT_PERCENT <= 100, "Highlight percent: 0..100");
static_assert(OV3660_WB_MODE >= 0 && OV3660_WB_MODE <= 4, "OV3660 white balance: 0..4");
}  // namespace Config
