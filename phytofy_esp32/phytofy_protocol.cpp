// PHYTOFY V1 port based on grow-with-light/phytofy, revision
// bf072b775bae2ff18f7c8fddec134c4c29c21eac (packet1.go and the V1 specification).
// Reference license: MIT License, Copyright (c) 2020 OSRAM. All rights reserved.
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

#include "phytofy_protocol.h"
#include "config.h"
#include <string.h>

namespace Phytofy {
namespace {
constexpr size_t HEADER_SIZE = 10;
constexpr size_t MAX_PACKET_SIZE = 64;  // Largest supported reply: FC9, 44 bytes.
constexpr uint8_t GET_SERIAL = 3, SET_ADDRESS = 4, GET_ADDRESS = 5;
constexpr uint8_t GET_INFO = 9, SET_LEDS = 12, GET_LEDS = 13, STOP_SCHEDULING = 20;
constexpr uint8_t PWM_BOTH_MODULES = 3;
uint8_t clientIPv4[4] = {};
uint32_t sequence = 0;
bool assignedBefore = false;
uint32_t lastAssignmentMs = 0;

uint32_t get32(const uint8_t* data) {
  return uint32_t(data[0]) | (uint32_t(data[1]) << 8) |
         (uint32_t(data[2]) << 16) | (uint32_t(data[3]) << 24);
}

void put32(uint8_t* data, uint32_t value) {
  for (int i = 0; i < 4; ++i) data[i] = uint8_t(value >> (8 * i));
}

uint16_t checksum(const uint8_t* data, size_t length) {
  // Equivalent to the reference lookup tables. Its returned CRC has swapped
  // bytes relative to the usual reflected 0xA001 accumulator, then is encoded
  // little-endian. ASCII "123456789" must produce wire bytes 4B 37.
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < length; ++i) {
    crc ^= data[i];
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 1) ? uint16_t((crc >> 1) ^ 0xA001) : uint16_t(crc >> 1);
    }
  }
  return uint16_t((crc << 8) | (crc >> 8));
}

struct Reply {
  uint8_t address = 0;
  uint8_t payload[32] = {};
  size_t length = 0;
};

// Replies may be partial, concatenated, stale, or surrounded by noise.
struct Receiver {
  uint8_t expectedHeader[HEADER_SIZE] = {};
  uint8_t bytes[MAX_PACKET_SIZE] = {};
  size_t used = 0;
  bool corrupt = false;
};

bool sendRequest(uint8_t address, uint8_t function, const uint8_t* payload,
                 size_t length, SendFrame send, Receiver& receiver) {
  if (!send || length > MAX_PACKET_SIZE - HEADER_SIZE - 2 || (length && !payload)) {
    return false;
  }
  receiver = {};
  uint8_t frame[MAX_PACKET_SIZE] = {};
  memcpy(frame, clientIPv4, 4);
  put32(frame + 4, ++sequence);
  frame[8] = address;
  frame[9] = function;
  if (length) memcpy(frame + HEADER_SIZE, payload, length);
  const size_t end = HEADER_SIZE + length;
  const uint16_t crc = checksum(frame, end);
  frame[end] = uint8_t(crc);
  frame[end + 1] = uint8_t(crc >> 8);
  memcpy(receiver.expectedHeader, frame, HEADER_SIZE);
  return send(frame, end + 2);
}

size_t replyPayloadSize(uint8_t function, uint8_t firstByte) {
  switch (function) {
    case GET_SERIAL: return 4;
    case SET_ADDRESS:
    case STOP_SCHEDULING: return firstByte == 1 ? 1 : (firstByte == 0 ? 2 : 0);
    case GET_ADDRESS: return firstByte == 0 ? 2 : 5;
    case GET_INFO: return 32;
    case GET_LEDS: return 25;
    default: return 0;
  }
}

bool takeReply(Receiver& receiver, Reply& reply) {
  for (size_t offset = 0; offset + HEADER_SIZE + 3 <= receiver.used; ++offset) {
    const uint8_t* frame = receiver.bytes + offset;
    const uint8_t* expected = receiver.expectedHeader;
    if (memcmp(frame, expected, 8) != 0 || frame[9] != expected[9]) continue;
    // Broadcast responses carry the replying lamp's address, not zero.
    if (!(addressValid(frame[8]) || frame[8] == 255)) continue;
    if (expected[8] != 0 && frame[8] != expected[8]) continue;
    const size_t payloadSize = replyPayloadSize(frame[9], frame[HEADER_SIZE]);
    if (!payloadSize) { receiver.corrupt = true; continue; }
    const size_t frameSize = HEADER_SIZE + payloadSize + 2;
    if (receiver.used - offset < frameSize) continue;
    const uint16_t actual = uint16_t(frame[frameSize - 2]) |
                            (uint16_t(frame[frameSize - 1]) << 8);
    if (actual != checksum(frame, frameSize - 2)) {
      receiver.corrupt = true;
      continue;
    }
    reply.address = frame[8];
    reply.length = payloadSize;
    memcpy(reply.payload, frame + HEADER_SIZE, payloadSize);
    const size_t consumed = offset + frameSize;
    memmove(receiver.bytes, receiver.bytes + consumed, receiver.used - consumed);
    receiver.used -= consumed;
    return true;
  }
  return false;
}

Result receiveReply(Receiver& receiver, Reply& reply, uint32_t start,
                    uint32_t timeoutMs, ReadBytes read) {
  if (!read) return Result::InvalidInput;
  while (uint32_t(millis() - start) < timeoutMs) {
    if (takeReply(receiver, reply)) return Result::Ok;
    // Retain a sliding window. No length field or start delimiter exists in V1.
    if (receiver.used == sizeof(receiver.bytes)) {
      memmove(receiver.bytes, receiver.bytes + 1, --receiver.used);
    }
    const uint32_t elapsed = uint32_t(millis() - start);
    if (elapsed >= timeoutMs) break;
    const uint32_t remaining = timeoutMs - elapsed;
    const uint32_t slice = remaining < 10 ? remaining : 10;
    const size_t room = sizeof(receiver.bytes) - receiver.used;
    const size_t received = read(receiver.bytes + receiver.used, room, slice);
    if (received > room) return Result::CommunicationError;
    receiver.used += received;
    if (received == 0) delay(1);
  }
  if (takeReply(receiver, reply)) return Result::Ok;
  return receiver.corrupt ? Result::InvalidReply : Result::Timeout;
}

Result exchange(uint8_t address, uint8_t function, const uint8_t* payload,
                size_t length, Reply& reply, SendFrame send, ReadBytes read) {
  if (!send || !read) return Result::InvalidInput;
  Receiver receiver;
  if (!sendRequest(address, function, payload, length, send, receiver)) {
    return Result::CommunicationError;
  }
  return receiveReply(receiver, reply, millis(), Config::REPLY_TIMEOUT_MS, read);
}

Result verifyAddress(uint32_t serial, uint8_t address, SendFrame send, ReadBytes read) {
  // FC5 remains available during the five-second FC3 suppression after FC4.
  uint8_t payload[4];
  put32(payload, serial);
  Reply reply;
  const Result result = exchange(0, GET_ADDRESS, payload, sizeof(payload), reply, send, read);
  if (result != Result::Ok) return result;
  if (reply.length == 2 && reply.payload[0] == 0) return Result::Rejected;
  if (reply.length != 5 || get32(reply.payload + 1) != serial) return Result::InvalidReply;
  if (reply.address != address || reply.payload[0] != address) return Result::AddressConflict;
  return Result::Ok;
}

Result getLeds(uint8_t address, LedState& state, SendFrame send, ReadBytes read) {
  const uint8_t config = PWM_BOTH_MODULES;
  Reply reply;
  // Go/OpenAPI send config; the prose specifies an empty FC13 request.
  // Try the second documented READ variant only on timeout, never retry FC12.
  Result result = exchange(address, GET_LEDS, &config, 1, reply, send, read);
  bool emptyRequest = false;
  if (result == Result::Timeout) {
    emptyRequest = true;
    result = exchange(address, GET_LEDS, nullptr, 0, reply, send, read);
  }
  if (result != Result::Ok) return result;
  if (reply.length != 25 || (reply.payload[0] & ~uint8_t(3)) != 0) {
    return Result::InvalidReply;  // Never interpret irradiance floats as PWM.
  }
  int values[6];
  for (int i = 0; i < 6; ++i) {
    const uint32_t value = get32(reply.payload + 1 + 4 * i);
    if (value > 100) return Result::InvalidReply;
    values[i] = int(value);
  }
  state = {reply.payload[0], {values[0], values[1], values[2], values[3], values[4], values[5]},
           emptyRequest};
  return Result::Ok;
}
}  // namespace

bool channelsValid(const Channels& channels) {
  const int values[] = {channels.uv, channels.blue, channels.green,
                        channels.red, channels.farRed, channels.white};
  int sum = 0;
  for (int value : values) {
    if (value < 0 || value > 100) return false;
    sum += value;
  }
  return sum < 300;
}

bool addressValid(uint8_t address) { return address >= 1 && address <= 247; }
bool isImplemented() { return true; }
void setClientIPv4(const uint8_t ip[4]) { memcpy(clientIPv4, ip, 4); }

Result discover(Fixture* fixtures, size_t capacity, size_t& count,
                SendFrame sendFrame, ReadBytes readBytes) {
  count = 0;
  if (!fixtures || capacity == 0 || !sendFrame || !readBytes) return Result::InvalidInput;
  // FC4 suppresses discovery replies for five seconds. Avoid interpreting that
  // documented silence as a missing fixture when commissioning lamps in turn.
  const uint32_t sinceAssignment = uint32_t(millis() - lastAssignmentMs);
  if (assignedBefore && sinceAssignment < 5000) delay(5000 - sinceAssignment);
  const uint8_t randomBackoff = 1;
  Receiver receiver;
  if (!sendRequest(0, GET_SERIAL, &randomBackoff, 1, sendFrame, receiver)) {
    return Result::CommunicationError;
  }
  const uint32_t start = millis();
  while (true) {
    Reply reply;
    const Result result = receiveReply(receiver, reply, start, Config::DISCOVERY_TIMEOUT_MS, readBytes);
    if (result != Result::Ok) {
      if (result == Result::Timeout && count != 0) return Result::Ok;
      return result;
    }
    const uint32_t serial = get32(reply.payload);
    size_t index = 0;
    while (index < count && fixtures[index].serial != serial) ++index;
    if (index < count) {
      if (fixtures[index].address != reply.address) return Result::AddressConflict;
      continue;
    }
    if (count == capacity) return Result::TooManyFixtures;
    fixtures[count++] = {serial, reply.address};
  }
}

Result commission(uint32_t serial, uint8_t address, FixtureInfo& info,
                  SendFrame sendFrame, ReadBytes readBytes) {
  if (serial == 0 || !addressValid(address)) return Result::InvalidInput;
  Fixture fixtures[Config::LAMP_COUNT];
  size_t count = 0;
  Result result = discover(fixtures, Config::LAMP_COUNT, count, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  bool found = false;
  uint8_t oldAddress = 255;
  for (size_t i = 0; i < count; ++i) {
    if (fixtures[i].serial == serial) {
      found = true;
      oldAddress = fixtures[i].address;
    } else if (fixtures[i].address == address) {
      return Result::AddressConflict;
    }
  }
  if (!found) return Result::NotCommissioned;
  if (oldAddress != address) {
    uint8_t payload[5];
    put32(payload, serial);
    payload[4] = address;
    Reply reply;
    result = exchange(0, SET_ADDRESS, payload, sizeof(payload), reply, sendFrame, readBytes);
    if (result != Result::Ok) return result;
    if (reply.length != 1 || reply.payload[0] != 1) return Result::Rejected;
    assignedBefore = true;
    lastAssignmentMs = millis();
  }
  result = verifyAddress(serial, address, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  Reply reply;
  result = exchange(address, GET_INFO, nullptr, 0, reply, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  info = {get32(reply.payload), get32(reply.payload + 4)};
  return Result::Ok;
}

Result readChannels(uint32_t serial, uint8_t address, LedState& state,
                    SendFrame sendFrame, ReadBytes readBytes) {
  if (!serial || !addressValid(address)) return Result::InvalidInput;
  const Result result = verifyAddress(serial, address, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  return getLeds(address, state, sendFrame, readBytes);
}

Result applyChannels(uint32_t serial, uint8_t address, const Channels& channels,
                     LedState& confirmed, SendFrame sendFrame, ReadBytes readBytes) {
  if (!serial || !addressValid(address) || !channelsValid(channels)) return Result::InvalidInput;
  Result result = verifyAddress(serial, address, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  Reply reply;
  result = exchange(address, STOP_SCHEDULING, nullptr, 0, reply, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  if (reply.length != 1 || reply.payload[0] != 1) return Result::Rejected;

  const int values[] = {channels.uv, channels.blue, channels.green,
                        channels.red, channels.farRed, channels.white};
  uint8_t payload[25] = {PWM_BOTH_MODULES};
  for (int i = 0; i < 6; ++i) put32(payload + 1 + 4 * i, uint32_t(values[i]));
  Receiver unused;
  if (!sendRequest(address, SET_LEDS, payload, sizeof(payload), sendFrame, unused)) {
    return Result::CommunicationError;
  }
  // FC12 never replies. Never retry a lighting write after an uncertain result.
  result = getLeds(address, confirmed, sendFrame, readBytes);
  if (result != Result::Ok) return result;
  const Channels& actual = confirmed.channels;
  if (confirmed.config != PWM_BOTH_MODULES || actual.uv != channels.uv ||
      actual.blue != channels.blue || actual.green != channels.green ||
      actual.red != channels.red || actual.farRed != channels.farRed || actual.white != channels.white) {
    return Result::ReadbackMismatch;
  }
  return Result::Applied;
}
}  // namespace Phytofy
