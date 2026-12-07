// XIAO ESP32-S3 Sense: requested JPEGs using the supplied Cam (1).py protocol.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WebServer.h>
#include <atomic>
#include <time.h>
#include "esp_camera.h"
#include "esp_jpg_decode.h"
#include "mqtt_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "config.h"
#include "capture_protocol.h"
#if __has_include("secrets.h")
#include "secrets.h"
#else
#include "secrets.example.h"
#endif

using CaptureProtocol::ShotSettings;
constexpr ShotSettings defaultShot{Config::JPEG_QUALITY, Config::AE_START_LEVEL,
    Config::WARMUP_FRAMES, Config::AUTO_HIGHLIGHT_BALANCE, -1};

struct CameraCommand {
  bool restart = false;
  ShotSettings shot = defaultShot;
  char requestId[CaptureProtocol::MAX_REQUEST_ID + 1] = {};
};

WebServer http(80);
esp_mqtt_client_handle_t localMqtt = nullptr;
esp_mqtt_client_handle_t cloudMqtt = nullptr;
QueueHandle_t commands = nullptr;
QueueHandle_t brokerUpdates = nullptr;
std::atomic<bool> localConnected{false};
std::atomic<unsigned> subscriptions{0};
std::atomic<bool> busy{false};
String baseTopic, localHost, macSuffix;
bool cameraReady = false;
bool ov3660TuningApplied = false;
const char* cameraError = "not_initialized";
const char* sensorName = "unknown";
unsigned imageWidth = 0, imageHeight = 0;
const char* lastCaptureError = nullptr;
const char* lastCaptureStage = "none";
uint32_t captureStarted = 0, lastCaptureElapsed = 0;
size_t lastFrameBytes = 0;
int lastAeLevel = Config::AE_START_LEVEL;
float lastHighlightPercent = -1;
unsigned lastExposureAttempts = 0;
unsigned discardedFrames = 0;
// Keep the most recent acquisition/transfer failure in RAM across broker reconnects.
char failedRequestId[CaptureProtocol::MAX_REQUEST_ID + 1] = {};
const char* failedCode = nullptr;
const char* failedStage = nullptr;
uint32_t failedAtMs = 0;
const char* lastExposureMode = "none";
bool announced = false;
uint32_t lastStatus = 0, lastWifiAttempt = 0;

bool publishJson(const String& topic, const JsonDocument& doc, bool retain = false) {
  if (!localMqtt || !localConnected || doc.overflowed()) return false;
  char payload[2048];
  if (measureJson(doc) >= sizeof(payload)) return false;
  const size_t length = serializeJson(doc, payload, sizeof(payload));
  // QoS 0 is bounded: never queue megabytes of image data while disconnected.
  return esp_mqtt_client_publish(localMqtt, topic.c_str(), payload, int(length), 0, retain) >= 0;
}

bool publishDone(const char* id, const char* error, size_t sent = 0, size_t expected = 0,
                 const char* stage = "command", bool captureDetails = false) {
  StaticJsonDocument<384> doc;
  doc["req_id"] = id;
  doc["status"] = error ? "error" : "ok";
  if (error) {
    doc["err"] = error;
    doc["stage"] = stage;
    if (captureDetails) {
      doc["capture_ms"] = lastCaptureElapsed;
      doc["warmup_discarded"] = discardedFrames;
    }
  }
  doc["sent_chunks"] = sent;
  doc["expected_chunks"] = expected;
  return publishJson(baseTopic + "/done", doc);
}

void rememberFailure(const char* id, const char* code, const char* stage) {
  strlcpy(failedRequestId, id, sizeof(failedRequestId));
  failedCode = code;
  failedStage = stage;
  failedAtMs = millis();
}

bool supportsExposureTarget(const sensor_t* sensor) {
  return sensor && (sensor->id.PID == OV3660_PID || sensor->id.PID == OV5640_PID);
}

void addImagingSettings(JsonDocument& doc) {
  // Record only a successfully applied profile, not merely requested settings.
  doc["ov3660_tuning_applied"] = ov3660TuningApplied;
  doc["warmup_frames"] = Config::WARMUP_FRAMES;
  doc["auto_highlight_balance"] = Config::AUTO_HIGHLIGHT_BALANCE;
  doc["http_ae_override"] = cameraReady && supportsExposureTarget(esp_camera_sensor_get());
  JsonObject exposure = doc.createNestedObject("last_exposure");
  exposure["mode"] = lastExposureMode;
  exposure["ae_level"] = lastAeLevel;
  exposure["attempts"] = lastExposureAttempts;
  if (lastHighlightPercent >= 0) {
    exposure["highlight_percent"] = lastHighlightPercent;
    exposure["target_met"] = lastHighlightPercent <= Config::MAX_HIGHLIGHT_PERCENT;
  }
  exposure["target_percent"] = Config::MAX_HIGHLIGHT_PERCENT;
  exposure["minimum_auto_ae"] = Config::MIN_AUTO_AE_LEVEL;
  if (!ov3660TuningApplied) return;
  JsonObject imaging = doc.createNestedObject("imaging");
  imaging["profile"] = "ov3660_still_v2";
  imaging["sharpness"] = Config::OV3660_SHARPNESS;
  imaging["denoise"] = Config::OV3660_DENOISE;
  imaging["ae_level"] = Config::AE_START_LEVEL;
  imaging["wb_mode"] = Config::OV3660_WB_MODE;
  imaging["pixel_correction"] = Config::OV3660_PIXEL_CORRECTION;
  imaging["lens_correction"] = Config::OV3660_LENS_CORRECTION;
}

void statusDocument(JsonDocument& doc, const char* state, const char* requestId = nullptr) {
  doc["state"] = state;
  doc["mqtt_shot_version"] = 1;
  doc["cam_id"] = Config::CAMERA_ID;
  doc["name"] = baseTopic.c_str();
  doc["ip"] = WiFi.localIP().toString();
  doc["mac"] = WiFi.macAddress();
  doc["sensor"] = sensorName;
  doc["width"] = imageWidth;
  doc["height"] = imageHeight;
  doc["jpeg_quality"] = Config::JPEG_QUALITY;
  doc["camera_ready"] = cameraReady;
  doc["mqtt_connected"] = localConnected.load();
  doc["local_broker"] = localHost.c_str();
  doc["busy"] = busy.load();
  doc["psram_bytes"] = ESP.getPsramSize();
  doc["free_psram_bytes"] = ESP.getFreePsram();
  doc["uptime_ms"] = millis();
  doc["last_capture_error"] = lastCaptureError;
  doc["last_capture_stage"] = lastCaptureStage;
  doc["last_capture_elapsed_ms"] = lastCaptureElapsed;
  doc["last_frame_bytes"] = lastFrameBytes;
  if (failedCode) {
    auto failure = doc.createNestedObject("last_mqtt_error");
    failure["req_id"] = failedRequestId;
    failure["err"] = failedCode;
    failure["stage"] = failedStage;
    failure["uptime_ms"] = failedAtMs;
  }
  if (!cameraReady) doc["camera_error"] = cameraError;
  if (requestId) doc["req_id"] = requestId;
  addImagingSettings(doc);
}

void publishStatus(const char* state, const char* requestId = nullptr, bool retain = true) {
  StaticJsonDocument<2048> doc;
  statusDocument(doc, state, requestId);
  publishJson(baseTopic + "/status", doc, retain);
}

bool initCamera() {
  ov3660TuningApplied = false;
  if (!psramFound()) {
    cameraError = "psram_not_found";
    return false;  // Do not silently substitute a small, lower-quality image.
  }
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  // Seeed XIAO ESP32S3 Sense expansion connector, NOT AI-Thinker ESP32-CAM.
  config.pin_pwdn = -1;
  config.pin_reset = -1;
  config.pin_xclk = 10;
  config.pin_sccb_sda = 40;
  config.pin_sccb_scl = 39;
  config.pin_d0 = 15;
  config.pin_d1 = 17;
  config.pin_d2 = 18;
  config.pin_d3 = 16;
  config.pin_d4 = 14;
  config.pin_d5 = 12;
  config.pin_d6 = 11;
  config.pin_d7 = 48;
  config.pin_vsync = 38;
  config.pin_href = 47;
  config.pin_pclk = 13;
  config.xclk_freq_hz = Config::XCLK_HZ;
  config.pixel_format = PIXFORMAT_JPEG;
  // The driver clamps this to the detected sensor's maximum before allocating.
  config.frame_size = FRAMESIZE_QSXGA;
  config.jpeg_quality = Config::JPEG_QUALITY;
  config.fb_count = 1;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  const esp_err_t result = esp_camera_init(&config);
  if (result != ESP_OK) {
    Serial.printf("[CAM] Initialization failed: %s\n", esp_err_to_name(result));
    cameraError = "camera_init_failed";
    return false;
  }
  sensor_t* sensor = esp_camera_sensor_get();
  if (!sensor) {
    cameraError = "sensor_not_found";
    esp_camera_deinit();
    return false;
  }
  framesize_t maximum;
  switch (sensor->id.PID) {
    case OV3660_PID: sensorName = "OV3660"; maximum = FRAMESIZE_QXGA; break;
    case OV2640_PID: sensorName = "OV2640"; maximum = FRAMESIZE_UXGA; break;
    case OV5640_PID: sensorName = "OV5640"; maximum = FRAMESIZE_QSXGA; break;
    default:
      cameraError = "unsupported_sensor";
      esp_camera_deinit();
      return false;
  }
  const framesize_t size = Config::FRAME_SIZE == FRAMESIZE_INVALID ? maximum : Config::FRAME_SIZE;
  if (size > maximum || size < FRAMESIZE_96X96 || sensor->set_framesize(sensor, size) != 0 ||
      sensor->set_quality(sensor, Config::JPEG_QUALITY) != 0 ||
      sensor->set_vflip(sensor, Config::VFLIP) != 0 ||
      sensor->set_hmirror(sensor, Config::HMIRROR) != 0 ||
      sensor->set_brightness(sensor, 0) != 0 || sensor->set_contrast(sensor, 0) != 0 ||
      sensor->set_saturation(sensor, 0) != 0 || sensor->set_whitebal(sensor, 1) != 0 ||
      sensor->set_gain_ctrl(sensor, 1) != 0 || sensor->set_exposure_ctrl(sensor, 1) != 0) {
    cameraError = "sensor_settings_failed";
    esp_camera_deinit();
    return false;
  }
  if (sensor->id.PID == OV3660_PID && Config::OV3660_TUNING) {
    // Use the driver's sensor-specific operations, not guessed register writes.
    if (sensor->set_sharpness(sensor, Config::OV3660_SHARPNESS) != 0 ||
        sensor->set_denoise(sensor, Config::OV3660_DENOISE) != 0 ||
        sensor->set_bpc(sensor, Config::OV3660_PIXEL_CORRECTION) != 0 ||
        sensor->set_wpc(sensor, Config::OV3660_PIXEL_CORRECTION) != 0 ||
        sensor->set_lenc(sensor, Config::OV3660_LENS_CORRECTION) != 0 ||
        sensor->set_ae_level(sensor, Config::AE_START_LEVEL) != 0 ||
        sensor->set_wb_mode(sensor, Config::OV3660_WB_MODE) != 0) {
      cameraError = "ov3660_tuning_failed";
      esp_camera_deinit();
      return false;
    }
    ov3660TuningApplied = true;
    Serial.printf("[CAM] OV3660 profile: sharpness=%d denoise=%d AE=%d WB=%d\n",
        Config::OV3660_SHARPNESS, Config::OV3660_DENOISE,
        Config::AE_START_LEVEL, Config::OV3660_WB_MODE);
  }
  imageWidth = resolution[size].width;
  imageHeight = resolution[size].height;
  cameraError = "";
  Serial.printf("[CAM] %s, %ux%u, JPEG quality=%d, PSRAM=%u bytes\n",
                sensorName, imageWidth, imageHeight, Config::JPEG_QUALITY, ESP.getPsramSize());
  return true;
}

void reportCaptureFailure(const char* error, const camera_fb_t* frame = nullptr) {
  lastCaptureError = error;
  lastCaptureElapsed = millis() - captureStarted;
  Serial.printf("[CAPTURE] %s at %s after %lu ms; bytes=%u, free PSRAM=%u\n",
                error, lastCaptureStage, static_cast<unsigned long>(lastCaptureElapsed),
                unsigned(lastFrameBytes), ESP.getFreePsram());
  if (frame) {
    Serial.printf("[CAPTURE] Received %ux%u format=%d; expected %ux%u JPEG\n",
                  unsigned(frame->width), unsigned(frame->height), int(frame->format),
                  imageWidth, imageHeight);
  }
}

camera_fb_t* captureSettledFrame(const ShotSettings& shot) {
  lastFrameBytes = 0;
  lastCaptureStage = "warmup";
  Serial.printf("[CAPTURE] Starting %ux%u JPEG quality=%d\n",
                imageWidth, imageHeight, shot.quality);
  // A single-buffer camera can hold an old frame while idle. Discard it and
  // several exposure-settling frames before returning the requested snapshot.
  for (int i = 0; i < shot.warmup; ++i) {
    camera_fb_t* old = esp_camera_fb_get();
    if (!old) {
      reportCaptureFailure("warmup_frame_timeout");
      return nullptr;
    }
    esp_camera_fb_return(old);
    ++discardedFrames;
    delay(Config::FRAME_SETTLE_MS);
  }
  lastCaptureStage = "snapshot";
  camera_fb_t* frame = esp_camera_fb_get();
  if (!frame) {
    reportCaptureFailure("snapshot_frame_timeout");
    return nullptr;
  }
  lastFrameBytes = frame->len;
  const char* error = nullptr;
  if (frame->format != PIXFORMAT_JPEG) error = "unexpected_pixel_format";
  else if (!frame->buf || frame->len < 4) error = "empty_or_short_jpeg";
  else if (frame->buf[0] != 0xFF || frame->buf[1] != 0xD8) error = "jpeg_missing_start";
  else if (!CaptureProtocol::completeJpeg(frame->buf, frame->len)) error = "jpeg_missing_end";
  else if (frame->width != imageWidth || frame->height != imageHeight) error = "frame_size_mismatch";
  if (error) {
    reportCaptureFailure(error, frame);
    esp_camera_fb_return(frame);
    return nullptr;
  }
  lastCaptureStage = "complete";
  lastCaptureElapsed = millis() - captureStarted;
  Serial.printf("[CAPTURE] Complete JPEG: %u bytes in %lu ms\n", unsigned(frame->len),
                static_cast<unsigned long>(lastCaptureElapsed));
  return frame;
}

struct HighlightMeter {
  const camera_fb_t* frame;
  size_t pixels = 0, highlights = 0;
};

size_t readMeterJpeg(void* arg, size_t index, uint8_t* buffer, size_t length) {
  const auto* meter = static_cast<HighlightMeter*>(arg);
  if (index >= meter->frame->len) return 0;
  length = min(length, meter->frame->len - index);
  if (buffer) memcpy(buffer, meter->frame->buf + index, length);
  return length;
}

bool countHighlights(void* arg, uint16_t, uint16_t, uint16_t width,
                     uint16_t height, uint8_t* rgb) {
  if (!rgb) return true;  // Decoder's start/end notifications.
  auto* meter = static_cast<HighlightMeter*>(arg);
  const size_t pixels = size_t(width) * height;
  for (size_t i = 0; i < pixels; ++i) {
    if (rgb[3*i] >= Config::HIGHLIGHT_THRESHOLD ||
        rgb[3*i+1] >= Config::HIGHLIGHT_THRESHOLD ||
        rgb[3*i+2] >= Config::HIGHLIGHT_THRESHOLD) ++meter->highlights;
  }
  meter->pixels += pixels;
  return true;
}

// No full RGB image is allocated. Inspect 1/8-scale decoder tiles, then either
// deliver this same JPEG or discard it and settle at a lower exposure target.
camera_fb_t* captureFreshFrame(const ShotSettings& shot) {
  captureStarted = millis();
  discardedFrames = 0;
  lastCaptureStage = "settings";
  lastCaptureElapsed = 0;
  lastCaptureError = nullptr;
  lastFrameBytes = 0;
  lastHighlightPercent = -1;
  lastExposureAttempts = 0;
  lastExposureMode = "sensor_default";
  if (!cameraReady) {
    reportCaptureFailure(cameraError);
    return nullptr;
  }
  sensor_t* sensor = esp_camera_sensor_get();
  const bool supported = supportsExposureTarget(sensor);
  if (!supported && (shot.explicitAe || shot.wb >= 0 || shot.balance != defaultShot.balance)) {
    reportCaptureFailure("unsupported_setting");
    return nullptr;
  }
  const bool automatic = supported && shot.balance;
  lastExposureMode = automatic ? "highlight_balance" : shot.explicitAe ? "ae_override" : "sensor_default";
  const int defaultWb = ov3660TuningApplied ? Config::OV3660_WB_MODE : 0;
  const bool changeQuality = shot.quality != defaultShot.quality;
  const bool changeWb = shot.wb >= 0 && shot.wb != defaultWb;
  int level = shot.ae;
  camera_fb_t* frame = nullptr;
  do {
    if (lastExposureAttempts == 0) {
      if (changeQuality && sensor->set_quality(sensor, shot.quality) != 0) {
        reportCaptureFailure("quality_setting_failed");
        break;
      }
      if (changeWb && sensor->set_wb_mode(sensor, shot.wb) != 0) {
        reportCaptureFailure("white_balance_setting_failed");
        break;
      }
    }
    lastCaptureStage = "exposure_setting";
    if (supported && sensor->set_ae_level(sensor, level) != 0) {
      reportCaptureFailure("exposure_setting_failed");
      break;
    }
    lastAeLevel = level;
    ++lastExposureAttempts;
    frame = captureSettledFrame(shot);
    if (!frame) break;
    if (!supported || (!automatic && !shot.explicitAe)) break;
    HighlightMeter meter{frame};
    if (esp_jpg_decode(frame->len, JPG_SCALE_8X, readMeterJpeg, countHighlights, &meter) != ESP_OK ||
        !meter.pixels) {
      lastCaptureStage = "highlight_meter";
      reportCaptureFailure("highlight_meter_failed");
      esp_camera_fb_return(frame);
      frame = nullptr;
      break;
    }
    lastHighlightPercent = 100.0f * meter.highlights / meter.pixels;
    Serial.printf("[EXPOSURE] AE=%d highlights=%.2f%% attempt=%u\n",
                  level, lastHighlightPercent, lastExposureAttempts);
    if (!automatic || lastHighlightPercent <= Config::MAX_HIGHLIGHT_PERCENT ||
        level <= Config::MIN_AUTO_AE_LEVEL || lastExposureAttempts >= 5) break;
    esp_camera_fb_return(frame);
    frame = nullptr;
    --level;
  } while (true);
  // Attempt every restoration, including after a partly applied setting failed.
  bool restored = !supported || sensor->set_ae_level(sensor, defaultShot.ae) == 0;
  if (changeQuality && sensor->set_quality(sensor, defaultShot.quality) != 0) restored = false;
  if (changeWb && sensor->set_wb_mode(sensor, defaultWb) != 0) restored = false;
  if (!restored) {
    if (frame) esp_camera_fb_return(frame);
    frame = nullptr;
    cameraReady = false;
    cameraError = "settings_restore_failed";
    lastCaptureStage = "restore";
    reportCaptureFailure(cameraError);
  }
  lastCaptureElapsed = millis() - captureStarted;
  return frame;
}

void sendSnapshot(const char* id, const ShotSettings& shot) {
  camera_fb_t* frame = captureFreshFrame(shot);
  if (!frame) {
    rememberFailure(id, lastCaptureError, lastCaptureStage);
    publishDone(id, lastCaptureError, 0, 0, lastCaptureStage, true);
    return;
  }
  const uint32_t started = millis();
  const uint32_t crc = CaptureProtocol::crc32(frame->buf, frame->len);
  const size_t expected = (frame->len + Config::CHUNK_BYTES - 1) / Config::CHUNK_BYTES;
  char metadata[768];
  const bool made = CaptureProtocol::metadata(metadata, sizeof(metadata), Config::CAMERA_ID,
      id, frame->len, Config::CHUNK_BYTES, crc, frame->width, frame->height,
      shot.quality, sensorName);
  StaticJsonDocument<2048> doc;
  const auto parseError = made ? deserializeJson(doc, metadata) : DeserializationError::InvalidInput;
  const time_t timestamp = time(nullptr);
  if (timestamp > 1700000000) doc["captured_unix_s"] = int64_t(timestamp);
  else doc["captured_unix_s"] = nullptr;
  doc["capture_uptime_ms"] = millis();
  addImagingSettings(doc);
  doc["mqtt_shot_version"] = 1;
  doc["warmup_frames"] = shot.warmup;
  doc["auto_highlight_balance"] = bool(shot.balance && supportsExposureTarget(esp_camera_sensor_get()));
  doc["warmup_discarded"] = discardedFrames;
  doc["capture_ms"] = lastCaptureElapsed;
  doc["ae_start"] = shot.ae;
  doc["wb_mode"] = shot.wb >= 0 ? shot.wb : esp_camera_sensor_get()->status.wb_mode;
  doc["mac"] = WiFi.macAddress();
  const char* error = nullptr;
  size_t sent = 0;
  if (parseError || !publishJson(baseTopic + "/meta", doc)) {
    error = "metadata_publish_failed";
  } else {
    const String prefix = baseTopic + "/image/" + id + "/chunk/";
    for (size_t offset = 0; offset < frame->len; offset += Config::CHUNK_BYTES) {
      if (!localConnected || WiFi.status() != WL_CONNECTED) {
        error = "connection_lost";
        break;
      }
      if (millis() - started > Config::TRANSFER_TIMEOUT_MS) {
        error = "transfer_timeout";
        break;
      }
      const size_t length = min(Config::CHUNK_BYTES, frame->len - offset);
      const String topic = prefix + String(sent);
      if (esp_mqtt_client_publish(localMqtt, topic.c_str(),
          reinterpret_cast<const char*>(frame->buf + offset), int(length), 0, false) < 0) {
        error = "chunk_publish_failed";
        break;
      }
      ++sent;
      delay(Config::CHUNK_PAUSE_MS);  // Allow Wi-Fi and other tasks to progress.
    }
  }
  esp_camera_fb_return(frame);
  const bool doneSent = publishDone(id, error, sent, expected, "transfer", true);
  if (error || !doneSent) rememberFailure(id, error ? error : "done_publish_failed", "transfer");
  Serial.printf("[IMAGE] %s: %u/%u chunks, %s\n", id, unsigned(sent),
                unsigned(expected), error ? error : "sent (receiver checks CRC)");
}

bool matchesTopic(esp_mqtt_event_handle_t event, const String& topic) {
  return event->topic_len == int(topic.length()) &&
         memcmp(event->topic, topic.c_str(), topic.length()) == 0;
}

void mqttEvent(void* context, esp_event_base_t, int32_t eventId, void* data) {
  auto* event = static_cast<esp_mqtt_event_handle_t>(data);
  const bool discovery = context != nullptr;
  if (eventId == MQTT_EVENT_CONNECTED) {
    if (discovery) {
      esp_mqtt_client_subscribe(event->client, Config::DISCOVERY_TOPIC, 0);
    } else {
      localConnected = true;
      subscriptions = 0;
      esp_mqtt_client_subscribe(event->client, (baseTopic + "/get").c_str(), 1);
      esp_mqtt_client_subscribe(event->client, (baseTopic + "/restart").c_str(), 1);
    }
  } else if (eventId == MQTT_EVENT_DISCONNECTED && !discovery) {
    localConnected = false;
    subscriptions = 0;
  } else if (eventId == MQTT_EVENT_SUBSCRIBED && !discovery) {
    ++subscriptions;
  } else if (eventId == MQTT_EVENT_ERROR) {
    Serial.printf("[MQTT] %s connection error; retrying automatically\n", discovery ? "Discovery" : "Local");
  } else if (eventId == MQTT_EVENT_DATA) {
    // Commands/IP messages must fit one event; never parse a truncated payload.
    if (event->current_data_offset != 0 || event->data_len != event->total_data_len ||
        event->data_len <= 0 || event->data_len > 192) return;
    if (discovery) {
      if (!matchesTopic(event, Config::DISCOVERY_TOPIC)) return;
      String candidate(event->data, event->data_len);
      candidate.trim();
      if (candidate.startsWith("{")) {
        StaticJsonDocument<256> doc;
        if (deserializeJson(doc, candidate) || !doc["ip"].is<const char*>()) return;
        candidate = doc["ip"].as<const char*>();
      }
      candidate.trim();
      IPAddress address;
      if (!address.fromString(candidate) || candidate != address.toString() ||
          address[0] == 0 || address[0] == 127 ||
          address[0] >= 224 || address == IPAddress(255, 255, 255, 255)) return;
      char ip[16];
      address.toString().toCharArray(ip, sizeof(ip));
      xQueueOverwrite(brokerUpdates, ip);
      return;
    }
    // Old retained commands must not capture on boot or cause restart loops.
    if (event->retain) return;
    CameraCommand command;
    if (matchesTopic(event, baseTopic + "/get")) command.restart = false;
    else if (matchesTopic(event, baseTopic + "/restart")) command.restart = true;
    else return;
    if (command.restart) {
      if (!CaptureProtocol::parseCommand(event->data, event->data_len, "restart", command.requestId)) return;
    } else {
      const char* error = CaptureProtocol::parseGet(event->data, event->data_len,
                                                  command.requestId, command.shot);
      if (error) {
        if (command.requestId[0]) publishDone(command.requestId, error, 0, 0, "validation");
        return;
      }
    }

    // QoS 1 commands may be delivered twice. Recent accepted IDs are not replayed.
    static char recent[8][CaptureProtocol::MAX_REQUEST_ID + 1] = {};
    static unsigned next = 0;
    for (const auto& id : recent) if (strcmp(id, command.requestId) == 0) return;
    if (command.restart && !Config::ALLOW_REMOTE_RESTART) {
      publishDone(command.requestId, "restart_disabled");
      return;
    }
    if (busy.exchange(true)) {
      publishDone(command.requestId, "busy");
      return;
    }
    if (xQueueSend(commands, &command, 0) != pdTRUE) {
      busy = false;
      publishDone(command.requestId, "busy");
      return;
    }
    strcpy(recent[next], command.requestId);
    next = (next + 1) % 8;
  }
}

esp_mqtt_client_handle_t startMqtt(const char* host, bool discovery) {
  esp_mqtt_client_config_t settings = {};
  const String clientId = "xiao-" + String(Config::CAMERA_ID) + "-" + macSuffix +
                          (discovery ? "-discovery" : "-local");
  const String statusTopic = baseTopic + "/status";
  settings.host = host;
  settings.port = discovery ? Config::CLOUD_PORT : Config::LOCAL_PORT;
  settings.transport = MQTT_TRANSPORT_OVER_TCP;
  settings.client_id = clientId.c_str();
  settings.username = discovery ? Secrets::CLOUD_USERNAME : Secrets::LOCAL_USERNAME;
  settings.password = discovery ? Secrets::CLOUD_PASSWORD : Secrets::LOCAL_PASSWORD;
  if (!settings.username[0]) settings.username = nullptr;
  if (!settings.password[0]) settings.password = nullptr;
  settings.keepalive = 30;
  settings.reconnect_timeout_ms = 5000;
  settings.network_timeout_ms = 5000;
  settings.buffer_size = 1024;
  settings.out_buffer_size = Config::CHUNK_BYTES + 256;
  settings.protocol_ver = MQTT_PROTOCOL_V_3_1_1;
  if (!discovery) {
    settings.lwt_topic = statusTopic.c_str();
    settings.lwt_msg = "{\"state\":\"offline\"}";
    settings.lwt_qos = 1;
    settings.lwt_retain = true;
  }
  auto client = esp_mqtt_client_init(&settings);
  if (!client) return nullptr;
  const auto registered = esp_mqtt_client_register_event(client,
      static_cast<esp_mqtt_event_id_t>(ESP_EVENT_ANY_ID), mqttEvent,
      discovery ? reinterpret_cast<void*>(1) : nullptr);
  if (registered != ESP_OK || esp_mqtt_client_start(client) != ESP_OK) {
    esp_mqtt_client_destroy(client);
    return nullptr;
  }
  return client;
}

void serveSnapshot() {
  const bool overrideAe = http.hasArg("ae");
  int requestedAe = 0;
  if (overrideAe) {
    const String value = http.arg("ae");
    // Accept exactly one digit with an optional minus; reject empty/malformed values.
    const unsigned digit = value.startsWith("-") ? 1 : 0;
    if (value.length() != digit + 1 || value[digit] < '0' || value[digit] > '5') {
      http.send(400, "text/plain", "ae must be an integer from -5 to 5");
      return;
    }
    requestedAe = value.toInt();
    if (!cameraReady || !supportsExposureTarget(esp_camera_sensor_get())) {
      http.send(409, "text/plain", "AE override requires a ready OV3660 or OV5640");
      return;
    }
  }
  if (busy.exchange(true)) {
    http.send(503, "text/plain", "Camera busy; try again after the current request.");
    return;
  }
  ShotSettings shot = defaultShot;
  if (overrideAe) {
    shot.explicitAe = true;
    shot.ae = requestedAe;
    shot.balance = false;
  }
  camera_fb_t* frame = captureFreshFrame(shot);
  if (!frame) {
    http.send(503, "text/plain", lastCaptureError);
  } else {
    http.sendHeader("Cache-Control", "no-store");
    http.sendHeader("X-AE-Level", String(lastAeLevel));
    http.sendHeader("X-Highlight-Percent", String(lastHighlightPercent, 3));
    http.sendHeader("X-Exposure-Mode", lastExposureMode);
    http.setContentLength(frame->len);
    http.send(200, "image/jpeg", "");
    auto socket = http.client();
    const uint32_t started = millis();
    size_t offset = 0;
    while (socket.connected() && offset < frame->len && millis() - started < Config::TRANSFER_TIMEOUT_MS) {
      const size_t n = socket.write(frame->buf + offset, min(size_t(4096), frame->len - offset));
      if (!n) break;
      offset += n;
      delay(1);
    }
    if (offset != frame->len) socket.stop();
    esp_camera_fb_return(frame);
  }
  busy = false;
}

void setup() {
  Serial.begin(115200);
  delay(1000);  // Do not wait forever for a USB Serial Monitor.
  Serial.setDebugOutput(true);  // Route camera-driver diagnostics to USB Serial.
  baseTopic = "CAM " + String(Config::CAMERA_ID);
  char suffix[13];
  snprintf(suffix, sizeof(suffix), "%012llX", ESP.getEfuseMac());
  macSuffix = suffix;
  commands = xQueueCreate(1, sizeof(CameraCommand));
  brokerUpdates = xQueueCreate(1, 16);
  if (!commands || !brokerUpdates) {
    Serial.println("[FATAL] Unable to allocate command queues");
    while (true) delay(1000);
  }
  cameraReady = initCamera();
  if (!cameraReady) Serial.printf("[CAM] Not ready: %s\n", cameraError);
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(("xiao-cam-" + String(Config::CAMERA_ID)).c_str());
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(Secrets::WIFI_SSID, Secrets::WIFI_PASSWORD);
  lastWifiAttempt = millis();
  configTime(0, 0, Config::NTP_SERVER);
  if (Config::ENABLE_HTTP) {
    http.on("/", HTTP_GET, [] {
      http.send(200, "text/html", "<!doctype html><meta name='viewport' content='width=device-width'>"
          "<title>XIAO snapshot</title><h1>XIAO camera</h1>"
          "<p><a href='/status'>Camera status</a></p>"
          "<button onclick=\"document.getElementById('photo').src='/jpg?t='+Date.now()\">Take photo</button>"
          "<p><img id='photo' style='max-width:100%' alt='Click Take photo'></p>");
    });
    http.on("/jpg", HTTP_GET, serveSnapshot);
    http.on("/status", HTTP_GET, [] {
      StaticJsonDocument<2048> doc;
      statusDocument(doc, "online");
      String response;
      serializeJson(doc, response);
      http.sendHeader("Cache-Control", "no-store");
      http.send(200, "application/json", response);
    });
    http.begin();
  }
  Serial.printf("[BOOT] %s; waiting for Wi-Fi. Images are sent only on request.\n", baseTopic.c_str());
}

void loop() {
  static String printedIp;
  if (WiFi.status() != WL_CONNECTED) {
    printedIp = "";
    announced = false;
    if (millis() - lastWifiAttempt >= Config::WIFI_RETRY_MS) {
      Serial.println("[WiFi] Reconnecting");
      WiFi.reconnect();
      lastWifiAttempt = millis();
    }
    delay(20);
    return;
  }
  const String currentIp = WiFi.localIP().toString();
  if (printedIp != currentIp) {
    Serial.printf("[WiFi] Camera IP: %s\n", currentIp.c_str());
    printedIp = currentIp;
  }
  if (Config::LOCAL_BROKER[0]) {
    localHost = Config::LOCAL_BROKER;
  } else {
    static uint32_t cloudAttempt = 0;
    if (!cloudMqtt && (!cloudAttempt || millis() - cloudAttempt >= 5000)) {
      cloudAttempt = millis();
      cloudMqtt = startMqtt(Config::CLOUD_BROKER, true);
    }
    char discovered[16];
    if (xQueueReceive(brokerUpdates, discovered, 0) == pdTRUE && localHost != discovered) {
      // Run only in loop(), after any capture has returned its frame buffer.
      if (localMqtt) {
        publishStatus("offline");
        esp_mqtt_client_stop(localMqtt);
        esp_mqtt_client_destroy(localMqtt);
        localMqtt = nullptr;
      }
      localConnected = false;
      subscriptions = 0;
      announced = false;
      localHost = discovered;
      Serial.printf("[DISCOVERY] Pi broker: %s\n", localHost.c_str());
    }
  }
  static uint32_t localAttempt = 0;
  if (!localMqtt && localHost.length() && (!localAttempt || millis() - localAttempt >= 5000)) {
    localAttempt = millis();
    localMqtt = startMqtt(localHost.c_str(), false);
  }
  if (!localConnected) announced = false;
  if (localConnected && subscriptions >= 2 && (!announced || millis() - lastStatus >= Config::STATUS_INTERVAL_MS)) {
    publishStatus("online");
    announced = true;
    lastStatus = millis();
  }
  CameraCommand command;
  if (xQueueReceive(commands, &command, 0) == pdTRUE) {
    if (command.restart) {
      publishStatus("restarting", command.requestId, false);
      delay(300);
      ESP.restart();
    } else {
      sendSnapshot(command.requestId, command.shot);
    }
    busy = false;
  }
  if (Config::ENABLE_HTTP) http.handleClient();
  delay(2);
}
