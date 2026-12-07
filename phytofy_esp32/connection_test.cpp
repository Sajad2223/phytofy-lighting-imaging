// Select PlatformIO environment "connection_test" to build this version.
// Single-fixture test: only PHYTOFY V1 FC3 (Get Serial Number) is transmitted.
// Reference: grow-with-light/phytofy, bf072b775bae2ff18f7c8fddec134c4c29c21eac,
// docs/ProtocolSpecificationAndSystemIntegration.md and core/packet1.go.
#ifdef PHYTOFY_CONNECTION_TEST

#include <Arduino.h>
#include <string.h>

constexpr int TX_PIN = 17;
constexpr int RX_PIN = 16;
constexpr int DIRECTION_PIN = 4;
constexpr uint32_t LAMP_BAUD = 921600;
constexpr uint32_t MONITOR_BAUD = 115200;
constexpr uint32_t CHECK_INTERVAL_MS = 1000;
constexpr uint32_t REPLY_TIMEOUT_MS = 1000;

HardwareSerial LampBus(2);
uint32_t requestNumber = 0;

struct ConnectionResult {
  bool sent = false;
  bool connected = false;
  uint32_t serial = 0;
  uint8_t address = 0;
  uint32_t receivedBytes = 0;
};

uint16_t phytofyCrc(const uint8_t* bytes, size_t length) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < length; ++i) {
    crc ^= bytes[i];
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 1) ? uint16_t((crc >> 1) ^ 0xA001) : uint16_t(crc >> 1);
    }
  }
  // Match the PHYTOFY reference's returned CRC and little-endian encoding.
  // ASCII "123456789" gives return value 0x374B and wire bytes 4B 37.
  return uint16_t((crc << 8) | (crc >> 8));
}

ConnectionResult checkConnection() {
  ConnectionResult result;
  uint8_t request[13] = {};  // 10-byte header, 1-byte payload, 2-byte CRC.
  ++requestNumber;
  // Client IPv4 stays zero: unused for this direct RS485 connection.
  for (int i = 0; i < 4; ++i) request[4 + i] = uint8_t(requestNumber >> (8 * i));
  request[8] = 0;   // Broadcast: no fixture address needs to be known.
  request[9] = 3;   // FC3: Get Serial Number.
  request[10] = 0;  // Disable random backoff for this SINGLE-fixture test.
  const uint16_t crc = phytofyCrc(request, 11);
  request[11] = uint8_t(crc);
  request[12] = uint8_t(crc >> 8);

  // Discard old input without allowing a noisy line to block forever.
  for (size_t i = 0; i < 256 && LampBus.available() > 0; ++i) LampBus.read();
  digitalWrite(DIRECTION_PIN, HIGH);
  delayMicroseconds(10);
  const size_t written = LampBus.write(request, sizeof(request));
  LampBus.flush(true);  // Wait for the last stop bit; preserve received bytes.
  digitalWrite(DIRECTION_PIN, LOW);
  result.sent = written == sizeof(request);
  if (!result.sent) return result;

  uint8_t reply[16] = {};  // FC3 response: header + uint32 serial + CRC.
  size_t used = 0;
  const uint32_t start = millis();
  while (uint32_t(millis() - start) < REPLY_TIMEOUT_MS) {
    if (LampBus.available() == 0) {
      delay(1);
      continue;
    }
    const int byte = LampBus.read();
    if (byte < 0) continue;
    ++result.receivedBytes;
    if (used == sizeof(reply)) {
      memmove(reply, reply + 1, sizeof(reply) - 1);
      --used;
    }
    reply[used++] = uint8_t(byte);
    if (used < sizeof(reply)) continue;
    // Ignore noise, stale replies and unrelated commands.
    if (memcmp(reply, request, 8) != 0 || reply[9] != 3) continue;
    if (!((reply[8] >= 1 && reply[8] <= 247) || reply[8] == 255)) continue;
    const uint16_t receivedCrc = uint16_t(reply[14]) | (uint16_t(reply[15]) << 8);
    if (phytofyCrc(reply, 14) != receivedCrc) continue;
    for (int i = 0; i < 4; ++i) result.serial |= uint32_t(reply[10 + i]) << (8 * i);
    result.address = reply[8];
    result.connected = true;
    return result;
  }
  return result;
}

void setup() {
  pinMode(DIRECTION_PIN, OUTPUT);
  digitalWrite(DIRECTION_PIN, LOW);
  Serial.begin(MONITOR_BAUD);
  LampBus.setRxBufferSize(256);
  LampBus.begin(LAMP_BAUD, SERIAL_8N1, RX_PIN, TX_PIN);
  delay(200);
  Serial.println("PHYTOFY connection test: ONE fixture, identification queries only.");
  Serial.println("UART2: 921600 8N1. TX=17 RX=16 EN=4. Serial Monitor: 115200.");
  Serial.println("Checking every second automatically; no Wi-Fi or Python needed.");
}

void loop() {
  if (!LampBus) {
    Serial.println("UART NOT READY");
    delay(CHECK_INTERVAL_MS);
    return;
  }
  const uint32_t start = millis();
  const ConnectionResult result = checkConnection();
  if (!result.sent) {
    Serial.printf("[%lu] UART WRITE FAILED\n", static_cast<unsigned long>(requestNumber));
  } else if (result.connected) {
    Serial.printf("[%lu] CONNECTED | serial=%lu | address=%u\n",
                  static_cast<unsigned long>(requestNumber),
                  static_cast<unsigned long>(result.serial), static_cast<unsigned int>(result.address));
  } else {
    Serial.printf("[%lu] NO VALID REPLY within %lu ms | received=%lu bytes\n",
                  static_cast<unsigned long>(requestNumber),
                  static_cast<unsigned long>(REPLY_TIMEOUT_MS),
                  static_cast<unsigned long>(result.receivedBytes));
  }
  const uint32_t elapsed = uint32_t(millis() - start);
  if (elapsed < CHECK_INTERVAL_MS) delay(CHECK_INTERVAL_MS - elapsed);
}

#endif
