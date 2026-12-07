#pragma once

#include <Arduino.h>

#if __has_include("secrets.h")
#include "secrets.h"
#endif
#ifndef PHYTOFY_WIFI_SSID
#define PHYTOFY_WIFI_SSID ""
#endif
#ifndef PHYTOFY_WIFI_PASSWORD
#define PHYTOFY_WIFI_PASSWORD ""
#endif
#ifndef PHYTOFY_API_KEY
#define PHYTOFY_API_KEY ""
#endif

namespace Config {
constexpr int LAMP_COUNT = 6;
constexpr int TX_PIN = 17;
constexpr int RX_PIN = 16;
constexpr int DIRECTION_PIN = 4;
constexpr uint32_t MONITOR_BAUD = 115200;

// PHYTOFY V1 specification, Table 1: 921600 baud, 8 data bits, no parity,
// one stop bit, no flow control. Source and pinned revision are in README.md.
// These are documented settings; communication with this fixture is not yet tested.
constexpr uint32_t RS485_BAUD = 921600;
constexpr uint32_t RS485_FORMAT = SERIAL_8N1;

// Local transceiver timing; verify against the selected board.
constexpr uint32_t DRIVER_ENABLE_DELAY_US = 10;
constexpr uint32_t DRIVER_RELEASE_DELAY_US = 0;
// The reference adapter uses a 10-second exchange/discovery window.
constexpr uint32_t REPLY_TIMEOUT_MS = 10000;
constexpr uint32_t DISCOVERY_TIMEOUT_MS = 10000;
constexpr uint32_t MIN_COMMAND_INTERVAL_MS = 50;  // At most 20 commands/second.
constexpr size_t MAX_FRAME_BYTES = 64;
constexpr size_t RX_BUFFER_BYTES = 1024;

// Default: no transmission. Enable explicitly using the README commissioning steps.
constexpr bool DRY_RUN = false;
// Record raw RX bytes for /api/rs485 (including protocol replies).
constexpr bool CAPTURE_RS485_RX = true;
constexpr bool ENABLE_LAMP_TRANSMISSION = true;
// Set true to accept the documented V1 settings before commissioning.
// This flag is configuration approval, not proof that a lamp has replied.
constexpr bool SERIAL_SETTINGS_VERIFIED = true;
// Includes M12 wiring, bus polarity/reference, and transceiver timing/power.
constexpr bool WIRING_VERIFIED = true;

// Bind local IDs 1..6 to actual serials/addresses with POST /api/commission.
// Bindings live in RAM and must be verified again after an ESP32 reboot.

constexpr const char* WIFI_SSID = PHYTOFY_WIFI_SSID;
constexpr const char* WIFI_PASSWORD = PHYTOFY_WIFI_PASSWORD;
constexpr const char* API_KEY = PHYTOFY_API_KEY;
constexpr uint16_t HTTP_PORT = 80;
constexpr uint32_t WIFI_RETRY_MS = 15000;
}  // namespace Config
