#pragma once

#include <stddef.h>
#include <stdint.h>

namespace Phytofy {
// Whole percentages. Keep signed integers so negative inputs are rejected.
struct Channels {
  int uv;
  int blue;
  int green;
  int red;       // Hyper Red
  int farRed;
  int white;
};

enum class Result {
  Ok,
  DryRun,
  Applied,
  InvalidInput,
  TransmissionDisabled,
  ProtocolUnavailable,
  CommunicationError,
  NotCommissioned,
  AddressConflict,
  Timeout,
  InvalidReply,
  Rejected,
  ReadbackMismatch,
  TooManyFixtures
};

struct Fixture {
  uint32_t serial = 0;
  uint8_t address = 0;
};

struct FixtureInfo {
  uint32_t firmware = 0;
  uint32_t hardware = 0;
};

struct LedState {
  uint8_t config = 0;
  Channels channels = {};
  bool usedEmptyRequest = false;  // Documented FC13 variant; see README.
};

// Transport callbacks operate on already verified frames; no raw HTTP endpoint.
using SendFrame = bool (*)(const uint8_t* data, size_t length);
using ReadBytes = size_t (*)(uint8_t* data, size_t capacity, uint32_t timeoutMs);

bool channelsValid(const Channels& channels);
bool addressValid(uint8_t address);
bool isImplemented();
void setClientIPv4(const uint8_t ip[4]);

// Explicit operations only: no discovery, assignment, or lighting on startup.
Result discover(Fixture* fixtures, size_t capacity, size_t& count,
                SendFrame sendFrame, ReadBytes readBytes);
Result commission(uint32_t serial, uint8_t address, FixtureInfo& info,
                  SendFrame sendFrame, ReadBytes readBytes);
Result readChannels(uint32_t serial, uint8_t address, LedState& state,
                    SendFrame sendFrame, ReadBytes readBytes);
Result applyChannels(uint32_t serial, uint8_t address, const Channels& channels,
                     LedState& confirmed,
                     SendFrame sendFrame, ReadBytes readBytes);
}  // namespace Phytofy
