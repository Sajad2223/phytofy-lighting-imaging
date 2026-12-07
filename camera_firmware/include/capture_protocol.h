#pragma once
// Portable wire-format helpers. These are also exercised by the offline tests.
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

namespace CaptureProtocol {
constexpr size_t MAX_REQUEST_ID = 64;

inline bool parseCommand(const char* data, size_t length, const char* action,
                         char (&requestId)[MAX_REQUEST_ID + 1]) {
  const size_t prefix = strlen(action);
  if (!data || length <= prefix + 1 || length > prefix + 1 + MAX_REQUEST_ID ||
      memcmp(data, action, prefix) != 0 || data[prefix] != ':') return false;
  const size_t count = length - prefix - 1;
  for (size_t i = 0; i < count; ++i) {
    const char c = data[prefix + 1 + i];
    if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
          (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.')) return false;
  }
  memcpy(requestId, data + prefix + 1, count);
  requestId[count] = '\0';
  return true;
}

// Plain get:<id> keeps the caller's defaults. Optional fields affect one frame.
struct ShotSettings {
  int quality, ae, warmup, balance, wb;
  bool explicitAe = false;
};

inline const char* parseGet(const char* data, size_t length,
                            char (&id)[MAX_REQUEST_ID + 1], ShotSettings& settings) {
  if (!data || length > 192) return "invalid_request";
  size_t pos = 0;
  while (pos < length && data[pos] != ';') ++pos;
  if (!parseCommand(data, pos, "get", id)) return "invalid_request_id";
  struct Field { const char* key; int low, high; int ShotSettings::*target; };
  static constexpr Field fields[] = {
      {"q", 8, 32, &ShotSettings::quality}, {"ae", -5, 5, &ShotSettings::ae},
      {"warmup", 1, 8, &ShotSettings::warmup}, {"balance", 0, 1, &ShotSettings::balance},
      {"wb", 0, 4, &ShotSettings::wb}};
  unsigned seen = 0;
  ShotSettings candidate = settings;
  while (pos < length) {
    size_t key = ++pos;
    while (pos < length && data[pos] != '=' && data[pos] != ';') ++pos;
    if (pos == length || data[pos] != '=') return "invalid_field";
    size_t index = 0;
    while (index < sizeof(fields)/sizeof(fields[0]) &&
           !(pos - key == strlen(fields[index].key) &&
             memcmp(data + key, fields[index].key, pos - key) == 0)) ++index;
    if (index == sizeof(fields)/sizeof(fields[0])) return "unknown_setting";
    if (seen & (1U << index)) return "duplicate_setting";
    seen |= 1U << index;
    ++pos;
    const bool negative = pos < length && data[pos] == '-';
    if (negative) ++pos;
    size_t start = pos;
    int value = 0;
    while (pos < length && data[pos] != ';') {
      if (pos - start >= 2 || data[pos] < '0' || data[pos] > '9') return "invalid_integer";
      value = 10 * value + data[pos++] - '0';
    }
    if (pos == start) return "invalid_integer";
    if (negative) value = -value;
    const Field& field = fields[index];
    if (value < field.low || value > field.high) return "setting_out_of_range";
    candidate.*(field.target) = value;
    if (field.target == &ShotSettings::ae) candidate.explicitAe = true;
  }
  settings = candidate;
  return nullptr;
}

inline uint32_t crc32(const uint8_t* data, size_t length) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < length; ++i) {
    crc ^= data[i];
    for (unsigned bit = 0; bit < 8; ++bit)
      crc = (crc >> 1) ^ ((crc & 1) ? 0xEDB88320u : 0);
  }
  return ~crc;  // Same CRC-32 as Python zlib.crc32().
}

inline bool completeJpeg(const uint8_t* data, size_t length) {
  return data && length >= 4 && data[0] == 0xFF && data[1] == 0xD8 &&
         data[length - 2] == 0xFF && data[length - 1] == 0xD9;
}

// requestId has passed parseCommand; sensor is one of the firmware's constants.
inline bool metadata(char* out, size_t capacity, unsigned cameraId, const char* requestId,
                     size_t length, size_t chunkSize, uint32_t crc, unsigned width,
                     unsigned height, int quality, const char* sensor) {
  if (!chunkSize || !length) return false;
  const int n = snprintf(out, capacity,
      "{\"status\":\"ready\",\"req_id\":\"%s\",\"cam_id\":%u,\"len\":%u,"
      "\"chunk_size\":%u,\"chunks\":%u,\"crc32\":\"%08X\","
      "\"chunk_topic_prefix\":\"CAM %u/image/%s/chunk\","
      "\"w\":%u,\"h\":%u,\"jpeg_quality\":%d,\"sensor\":\"%s\"}",
      requestId, cameraId, unsigned(length), unsigned(chunkSize),
      unsigned((length + chunkSize - 1) / chunkSize), unsigned(crc), cameraId,
      requestId, width, height, quality, sensor);
  return n >= 0 && size_t(n) < capacity;
}
}  // namespace CaptureProtocol
