#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <string.h>

#include "config.h"
#include "phytofy_protocol.h"

HardwareSerial Rs485(2);
WebServer server(Config::HTTP_PORT);

struct LampBinding {
  uint32_t serial = 0;
  uint8_t address = 0;
  Phytofy::FixtureInfo info = {};
  bool ready = false;
};
struct LampRequest {
  bool present = false;
  Phytofy::Channels channels = {};
  Phytofy::Result result = Phytofy::Result::DryRun;
};
struct LampReadback {
  bool present = false;
  Phytofy::LedState state = {};
  uint32_t atMs = 0;
};

LampBinding lamps[Config::LAMP_COUNT];
LampRequest lastRequests[Config::LAMP_COUNT];
LampReadback lastReadbacks[Config::LAMP_COUNT];
uint32_t txBytes = 0, rxBytes = 0, lastRxMs = 0;
uint8_t recentRx[64] = {};
size_t recentRxCount = 0;
bool uartReady = false, wifiConfigured = false, serverStarted = false;

const char* resultName(Phytofy::Result result) {
  switch (result) {
    case Phytofy::Result::Ok: return "ok";
    case Phytofy::Result::DryRun: return "dry_run";
    case Phytofy::Result::Applied: return "applied";
    case Phytofy::Result::InvalidInput: return "invalid_input";
    case Phytofy::Result::TransmissionDisabled: return "transmission_disabled";
    case Phytofy::Result::ProtocolUnavailable: return "protocol_unavailable";
    case Phytofy::Result::NotCommissioned: return "not_commissioned";
    case Phytofy::Result::AddressConflict: return "address_conflict";
    case Phytofy::Result::Timeout: return "reply_timeout";
    case Phytofy::Result::InvalidReply: return "invalid_reply";
    case Phytofy::Result::Rejected: return "fixture_rejected_command";
    case Phytofy::Result::ReadbackMismatch: return "readback_mismatch";
    case Phytofy::Result::TooManyFixtures: return "too_many_fixtures";
    default: return "communication_error";
  }
}

const char* jsonBool(bool value) { return value ? "true" : "false"; }

bool addressMapComplete() {
  for (const auto& lamp : lamps) if (!lamp.ready) return false;
  return true;
}

bool transmissionAllowed() {
  // Discovery and commissioning must work before any local lamp is mapped.
  return !Config::DRY_RUN && Config::ENABLE_LAMP_TRANSMISSION &&
         Config::SERIAL_SETTINGS_VERIFIED && Config::WIRING_VERIFIED &&
         Phytofy::isImplemented() && uartReady;
}

void recordRx(uint8_t value) {
  ++rxBytes;
  lastRxMs = millis();
  if (!Config::CAPTURE_RS485_RX) return;
  if (recentRxCount == sizeof(recentRx)) {
    memmove(recentRx, recentRx + 1, sizeof(recentRx) - 1);
    --recentRxCount;
  }
  recentRx[recentRxCount++] = value;
}

void captureRs485Rx() {
  // Called only outside synchronous protocol operations. Replies read by the
  // protocol are recorded by readRs485Bytes instead, so they are never stolen.
  if (!Config::CAPTURE_RS485_RX || !uartReady) return;
  for (size_t i = 0; i < sizeof(recentRx) && Rs485.available() > 0; ++i) {
    const int value = Rs485.read();
    if (value < 0) break;
    recordRx(uint8_t(value));
  }
}

bool sendRs485Frame(const uint8_t* data, size_t length) {
  if (!transmissionAllowed() || !data || !length || length > Config::MAX_FRAME_BYTES) return false;
  static bool sentBefore = false;
  static uint32_t lastStart = 0;
  const uint32_t elapsed = uint32_t(millis() - lastStart);
  if (sentBefore && elapsed < Config::MIN_COMMAND_INTERVAL_MS) {
    delay(Config::MIN_COMMAND_INTERVAL_MS - elapsed);
  }
  lastStart = millis();
  sentBefore = true;
  digitalWrite(Config::DIRECTION_PIN, HIGH);
  delayMicroseconds(Config::DRIVER_ENABLE_DELAY_US);
  const size_t written = Rs485.write(data, length);
  Rs485.flush(true);  // Wait for final stop bit, preserving RX.
  delayMicroseconds(Config::DRIVER_RELEASE_DELAY_US);
  digitalWrite(Config::DIRECTION_PIN, LOW);
  txBytes += written;
  return written == length;
}

size_t readRs485Bytes(uint8_t* data, size_t capacity, uint32_t timeoutMs) {
  if (!transmissionAllowed() || !data || !capacity || capacity > Config::MAX_FRAME_BYTES ||
      timeoutMs == 0 || timeoutMs > Config::REPLY_TIMEOUT_MS) return 0;
  size_t received = 0;
  const uint32_t start = millis();
  while (received < capacity && uint32_t(millis() - start) < timeoutMs) {
    if (Rs485.available() > 0) {
      const int value = Rs485.read();
      if (value >= 0) {
        data[received++] = uint8_t(value);
        recordRx(uint8_t(value));
      }
    } else if (received) {
      break;  // Let the parser process a complete reply without waiting longer.
    } else {
      delay(1);
    }
  }
  return received;
}

Phytofy::Result prepareBus() {
  if (Config::DRY_RUN) return Phytofy::Result::DryRun;
  if (!transmissionAllowed()) return Phytofy::Result::TransmissionDisabled;
  const auto ip = WiFi.localIP();
  const uint8_t octets[] = {ip[0], ip[1], ip[2], ip[3]};
  Phytofy::setClientIPv4(octets);
  return Phytofy::Result::Ok;
}

// Public C++ API. lampId is a local label mapped by an explicit commissioning call.
Phytofy::Result setLampChannels(int lampId, int uv, int blue, int green,
                               int red, int farRed, int white) {
  const Phytofy::Channels channels = {uv, blue, green, red, farRed, white};
  if (lampId < 1 || lampId > Config::LAMP_COUNT || !Phytofy::channelsValid(channels)) {
    return Phytofy::Result::InvalidInput;
  }
  Phytofy::Result result = prepareBus();
  if (result == Phytofy::Result::DryRun) {
    Serial.printf("DRY RUN lamp=%d UV-A=%d%% Blue=%d%% Green=%d%% HyperRed=%d%% "
                  "FarRed=%d%% White=%d%%; would verify address, pause schedules, "
                  "set PWM, read back; no bytes sent\n", lampId, uv, blue, green, red, farRed, white);
  } else if (result == Phytofy::Result::Ok) {
    const LampBinding& lamp = lamps[lampId - 1];
    if (!lamp.ready) return Phytofy::Result::NotCommissioned;
    lastReadbacks[lampId - 1] = {};
    Phytofy::LedState confirmed;
    result = Phytofy::applyChannels(lamp.serial, lamp.address, channels, confirmed,
                                    sendRs485Frame, readRs485Bytes);
    if (result == Phytofy::Result::Applied || result == Phytofy::Result::ReadbackMismatch) {
      lastReadbacks[lampId - 1] = {true, confirmed, millis()};
    }
  } else {
    return result;
  }
  lastRequests[lampId - 1] = {true, channels, result};
  return result;
}

String channelsJson(const Phytofy::Channels& channels) {
  return String("{\"uv\":") + channels.uv + ",\"blue\":" + channels.blue +
         ",\"green\":" + channels.green + ",\"red\":" + channels.red +
         ",\"far_red\":" + channels.farRed + ",\"white\":" + channels.white + "}";
}

String readbackJson(int index) {
  const LampReadback& readback = lastReadbacks[index];
  if (!readback.present) return "null";
  return String("{\"at_uptime_ms\":") + readback.atMs + ",\"config\":" + readback.state.config +
         ",\"levels\":" + channelsJson(readback.state.channels) +
         ",\"fc13_empty_request\":" + jsonBool(readback.state.usedEmptyRequest) + "}";
}

void sendJson(int code, const String& body) {
  server.sendHeader("Cache-Control", "no-store");
  server.send(code, "application/json", body);
}

void sendOperationResult(Phytofy::Result result, uint32_t previousTx, const String& fields,
                         bool readConfirmed = false) {
  const bool ok = result == Phytofy::Result::Ok || result == Phytofy::Result::Applied ||
                  result == Phytofy::Result::DryRun;
  int code = ok ? 200 : 502;
  if (result == Phytofy::Result::InvalidInput) code = 400;
  if (result == Phytofy::Result::TransmissionDisabled) code = 503;
  if (result == Phytofy::Result::NotCommissioned || result == Phytofy::Result::AddressConflict) code = 409;
  sendJson(code, String("{\"ok\":") + jsonBool(ok) + ",\"result\":\"" + resultName(result) +
                 "\",\"transmitted\":" + jsonBool(txBytes != previousTx) +
                 ",\"lamp_confirmed\":" + jsonBool(result == Phytofy::Result::Applied || readConfirmed) +
                 fields + "}");
}

bool authorized() {
  if (Config::API_KEY[0] == '\0' || server.header("X-API-Key") == Config::API_KEY) return true;
  sendJson(401, "{\"ok\":false,\"error\":\"invalid_api_key\"}");
  return false;
}

bool parseWholeNumber(const String& text, uint32_t maximum, uint32_t& result) {
  if (text.length() == 0 || text.length() > 10) return false;
  uint32_t value = 0;
  for (size_t i = 0; i < text.length(); ++i) {
    if (text[i] < '0' || text[i] > '9') return false;
    const uint32_t digit = uint32_t(text[i] - '0');
    if (digit > maximum || value > (maximum - digit) / 10) return false;
    value = value * 10 + digit;
  }
  result = value;
  return true;
}

bool parseForm(const char* const* fields, const uint32_t* limits, uint32_t* values, size_t count) {
  String type = server.header("Content-Type");
  const int separator = type.indexOf(';');
  if (separator >= 0) type = type.substring(0, separator);
  type.trim();
  if (!type.equalsIgnoreCase("application/x-www-form-urlencoded")) {
    sendJson(415, "{\"ok\":false,\"error\":\"use_urlencoded_form\"}");
    return false;
  }
  bool valid = server.args() == int(count);
  for (size_t i = 0; i < count; ++i) {
    valid = valid && server.hasArg(fields[i]) && parseWholeNumber(server.arg(fields[i]), limits[i], values[i]);
  }
  if (!valid) sendJson(400, "{\"ok\":false,\"error\":\"invalid_fields\"}");
  return valid;
}

void handleSetLamp() {
  if (!authorized()) return;
  const char* fields[] = {"lamp_id", "uv", "blue", "green", "red", "far_red", "white"};
  const uint32_t limits[] = {Config::LAMP_COUNT, 100, 100, 100, 100, 100, 100};
  uint32_t values[7] = {};
  if (!parseForm(fields, limits, values, 7)) return;
  const Phytofy::Channels channels = {int(values[1]), int(values[2]), int(values[3]),
                                      int(values[4]), int(values[5]), int(values[6])};
  if (values[0] < 1 || !Phytofy::channelsValid(channels)) {
    sendJson(400, "{\"ok\":false,\"error\":\"invalid_levels\",\"detail\":"
                  "\"Use lamp_id 1..6, whole levels 0..100, and a sum strictly below 300.\"}");
    return;
  }
  const uint32_t before = txBytes;
  const auto result = setLampChannels(int(values[0]), channels.uv, channels.blue, channels.green,
                                      channels.red, channels.farRed, channels.white);
  sendOperationResult(result, before, String(",\"lamp_id\":") + values[0] +
                       ",\"requested\":" + channelsJson(channels) +
                       ",\"readback\":" + readbackJson(int(values[0]) - 1));
}

void handleDiscover() {
  if (!authorized() || !parseForm(nullptr, nullptr, nullptr, 0)) return;
  const uint32_t before = txBytes;
  Phytofy::Fixture fixtures[Config::LAMP_COUNT];
  size_t count = 0;
  auto result = prepareBus();
  if (result == Phytofy::Result::Ok) {
    result = Phytofy::discover(fixtures, Config::LAMP_COUNT, count, sendRs485Frame, readRs485Bytes);
  } else if (result == Phytofy::Result::DryRun) {
    Serial.println("DRY RUN: would discover fixture serials with FC3; no bytes sent.");
  }
  String fields = ",\"fixtures\":[";
  for (size_t i = 0; i < count; ++i) {
    if (i) fields += ",";
    fields += String("{\"serial\":") + fixtures[i].serial + ",\"address\":" + fixtures[i].address + "}";
  }
  fields += "]";
  sendOperationResult(result, before, fields);
}

void handleCommission() {
  if (!authorized()) return;
  const char* fields[] = {"lamp_id", "serial", "address"};
  const uint32_t limits[] = {Config::LAMP_COUNT, UINT32_MAX, 247};
  uint32_t values[3] = {};
  if (!parseForm(fields, limits, values, 3)) return;
  const uint32_t before = txBytes;
  if (values[0] == 0 || values[1] == 0 || values[2] == 0) {
    sendOperationResult(Phytofy::Result::InvalidInput, before, "");
    return;
  }
  const int index = int(values[0]) - 1;
  const uint32_t serial = values[1];
  const uint8_t address = uint8_t(values[2]);
  for (int i = 0; i < Config::LAMP_COUNT; ++i) {
    if (i != index && lamps[i].ready && (lamps[i].serial == serial || lamps[i].address == address)) {
      sendOperationResult(Phytofy::Result::AddressConflict, before, "");
      return;
    }
  }
  auto result = prepareBus();
  Phytofy::FixtureInfo info;
  if (result == Phytofy::Result::Ok) {
    // An interrupted reassignment must not leave a formerly valid binding active.
    lamps[index] = {};
    lastRequests[index] = {};
    lastReadbacks[index] = {};
    result = Phytofy::commission(serial, address, info, sendRs485Frame, readRs485Bytes);
    if (result == Phytofy::Result::Ok) lamps[index] = {serial, address, info, true};
  } else if (result == Phytofy::Result::DryRun) {
    Serial.printf("DRY RUN: would discover, assign serial=%lu address=%u to lamp=%lu, "
                  "and verify address/info; no bytes sent.\n",
                  static_cast<unsigned long>(serial), address, static_cast<unsigned long>(values[0]));
  }
  sendOperationResult(result, before, String(",\"lamp_id\":") + values[0] + ",\"serial\":" + serial +
                       ",\"address\":" + address + ",\"commissioned\":" + jsonBool(result == Phytofy::Result::Ok) +
                       ",\"firmware_version\":" + info.firmware + ",\"hardware_version\":" + info.hardware);
}

void handleReadLamp() {
  if (!authorized()) return;
  uint32_t lampId = 0;
  if (server.args() != 1 || !parseWholeNumber(server.arg("lamp_id"), Config::LAMP_COUNT, lampId) || !lampId) {
    sendJson(400, "{\"ok\":false,\"error\":\"provide_lamp_id_1_to_6\"}");
    return;
  }
  const int index = int(lampId) - 1;
  const uint32_t before = txBytes;
  auto result = prepareBus();
  if (result == Phytofy::Result::Ok) {
    lastReadbacks[index] = {};
    if (!lamps[index].ready) result = Phytofy::Result::NotCommissioned;
    else {
      Phytofy::LedState state;
      result = Phytofy::readChannels(lamps[index].serial, lamps[index].address, state,
                                     sendRs485Frame, readRs485Bytes);
      if (result == Phytofy::Result::Ok) lastReadbacks[index] = {true, state, millis()};
    }
  } else if (result == Phytofy::Result::DryRun) {
    Serial.printf("DRY RUN: would read lamp=%lu with FC5/FC13; no bytes sent.\n",
                  static_cast<unsigned long>(lampId));
  }
  sendOperationResult(result, before, String(",\"lamp_id\":") + lampId +
                       ",\"readback\":" + readbackJson(index), result == Phytofy::Result::Ok);
}

void handleStatus() {
  if (!authorized()) return;
  String body;
  body.reserve(4000);
  body = String("{\"ok\":true,\"uptime_ms\":") + millis() +
         ",\"wifi_connected\":" + jsonBool(WiFi.status() == WL_CONNECTED) +
         ",\"ip\":\"" + WiFi.localIP().toString() + "\",\"dry_run\":" + jsonBool(Config::DRY_RUN) +
         ",\"protocol_implemented\":" + jsonBool(Phytofy::isImplemented()) +
         ",\"transmission_enabled\":" + jsonBool(Config::ENABLE_LAMP_TRANSMISSION) +
         ",\"transmission_allowed\":" + jsonBool(transmissionAllowed()) +
         ",\"serial_settings_verified\":" + jsonBool(Config::SERIAL_SETTINGS_VERIFIED) +
         ",\"wiring_verified\":" + jsonBool(Config::WIRING_VERIFIED) +
         ",\"address_map_complete\":" + jsonBool(addressMapComplete()) +
         ",\"uart_ready\":" + jsonBool(uartReady) + ",\"rs485_baud\":" + Config::RS485_BAUD +
         ",\"rs485_format_code\":" + Config::RS485_FORMAT + ",\"tx_bytes\":" + txBytes +
         ",\"rx_bytes\":" + rxBytes + ",\"physical_state_known\":false,\"lamps\":[";
  for (int i = 0; i < Config::LAMP_COUNT; ++i) {
    if (i) body += ",";
    body += String("{\"lamp_id\":") + (i + 1) + ",\"address_configured\":" + jsonBool(lamps[i].ready) +
            ",\"serial\":" + lamps[i].serial + ",\"address\":" + lamps[i].address +
            ",\"firmware_version\":" + lamps[i].info.firmware + ",\"hardware_version\":" + lamps[i].info.hardware +
            ",\"last_request\":";
    if (lastRequests[i].present) {
      body += String("{\"result\":\"") + resultName(lastRequests[i].result) +
              "\",\"requested\":" + channelsJson(lastRequests[i].channels) + "}";
    } else body += "null";
    body += String(",\"last_readback\":") + readbackJson(i) + "}";
  }
  sendJson(200, body + "]}");
}

void handleRs485Status() {
  if (!authorized()) return;
  String hex;
  hex.reserve(sizeof(recentRx) * 3);
  for (size_t i = 0; i < recentRxCount; ++i) {
    char byteText[4];
    snprintf(byteText, sizeof(byteText), "%02X", static_cast<unsigned int>(recentRx[i]));
    if (i) hex += " ";
    hex += byteText;
  }
  sendJson(200, String("{\"ok\":true,\"capture_enabled\":") + jsonBool(Config::CAPTURE_RS485_RX && uartReady) +
                 ",\"rs485_baud\":" + Config::RS485_BAUD + ",\"rs485_format_code\":" + Config::RS485_FORMAT +
                 ",\"rx_bytes\":" + rxBytes + ",\"tx_bytes\":" + txBytes +
                 ",\"last_rx_ms\":" + lastRxMs + ",\"recent_rx_hex\":\"" + hex + "\",\"lamp_confirmed\":false}");
}

void setup() {
  pinMode(Config::DIRECTION_PIN, OUTPUT);
  digitalWrite(Config::DIRECTION_PIN, LOW);
  Serial.begin(Config::MONITOR_BAUD);
  Rs485.setRxBufferSize(Config::RX_BUFFER_BYTES);
  Rs485.begin(Config::RS485_BAUD, Config::RS485_FORMAT, Config::RX_PIN, Config::TX_PIN);
  uartReady = static_cast<bool>(Rs485);
  Serial.println("PHYTOFY V1 controller: discovery, commissioning, PWM control and readback ready.");
  Serial.printf("Dry run: %s. Transmission allowed: %s. UART2: %lu baud, format code %lu.\n",
                jsonBool(Config::DRY_RUN), jsonBool(transmissionAllowed()),
                static_cast<unsigned long>(Config::RS485_BAUD), static_cast<unsigned long>(Config::RS485_FORMAT));
  const char* headers[] = {"Content-Type", "X-API-Key"};
  server.collectHeaders(headers, 2);
  server.on("/api/status", HTTP_GET, handleStatus);
  server.on("/api/rs485", HTTP_GET, handleRs485Status);
  server.on("/api/lamp", HTTP_POST, handleSetLamp);
  server.on("/api/lamp", HTTP_GET, handleReadLamp);
  server.on("/api/discover", HTTP_POST, handleDiscover);
  server.on("/api/commission", HTTP_POST, handleCommission);
  server.onNotFound([]() {
    const String path = server.uri();
    if (path == "/api/lamp" || path == "/api/status" || path == "/api/rs485" ||
        path == "/api/discover" || path == "/api/commission") {
      const char* allow = path == "/api/lamp" ? "GET, POST" :
                          (path == "/api/discover" || path == "/api/commission" ? "POST" : "GET");
      server.sendHeader("Allow", allow);
      sendJson(405, "{\"ok\":false,\"error\":\"method_not_allowed\"}");
    } else sendJson(404, "{\"ok\":false,\"error\":\"not_found\"}");
  });
  wifiConfigured = Config::WIFI_SSID[0] != '\0' &&
                   strcmp(Config::WIFI_SSID, "YOUR_WIFI_SSID") != 0;
  if (!wifiConfigured) {
    Serial.println("Copy secrets.h.example to secrets.h and enter your Wi-Fi credentials.");
    return;
  }
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(Config::WIFI_SSID, Config::WIFI_PASSWORD);
  Serial.println("Connecting to Wi-Fi; HTTP address will appear here.");
}

void loop() {
  captureRs485Rx();
  static bool wasConnected = false;
  static uint32_t lastRetry = 0;
  const bool connected = WiFi.status() == WL_CONNECTED;
  if (connected) {
    if (!serverStarted) {
      server.begin();
      serverStarted = true;
    }
    if (!wasConnected) {
      Serial.printf("HTTP ready: http://%s:%u/api/status\n",
                    WiFi.localIP().toString().c_str(), Config::HTTP_PORT);
    }
    server.handleClient();  // Synchronous: only one bus transaction at a time.
  } else if (wifiConfigured && uint32_t(millis() - lastRetry) >= Config::WIFI_RETRY_MS) {
    lastRetry = millis();
    WiFi.reconnect();
    Serial.println("Wi-Fi disconnected; retrying. No lamp commands are queued.");
  }
  wasConnected = connected;
  delay(2);
}
