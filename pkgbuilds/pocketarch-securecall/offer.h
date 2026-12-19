// SPDX-License-Identifier: MIT
// The SMS that offers an encrypted call or a key exchange to another PocketArch phone: 77 bytes
// in one binary SMS to port 16180 (docs/PLAN-E2E-ANRUFE.md, "SMS-Format"). Anybody can send an
// SMS, with any sender number, and it is read without anyone tapping anything: decode() takes
// exactly this layout and nothing else, and refuses everything it does not know.
//
//   byte  0  2  "PA"
//         2  1  version 1
//         3  1  type: 1 call offer, 2 key offer
//         4 16  nonce N (random, new for every offer)
//        20  4  time, Unix seconds, big endian
//        24 20  Jami account id (SHA-1 of the account's public key)
//        44 32  Jami device id
//        76  1  flags: bit 0 relay only, bit 1 call back without mobile network (stage 5)
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>

namespace securecall {

constexpr std::size_t kOfferSize = 77;
constexpr std::uint8_t kOfferVersion = 1;
constexpr std::uint8_t kFlagRelayOnly = 0x01;
constexpr std::uint8_t kFlagCallBack = 0x02;
constexpr std::uint8_t kKnownFlags = kFlagRelayOnly | kFlagCallBack;

enum class OfferType : std::uint8_t { Call = 1, Key = 2 };

struct Offer {
    OfferType type = OfferType::Call;
    std::array<std::uint8_t, 16> nonce {};
    std::uint32_t time = 0;
    std::array<std::uint8_t, 20> account {};
    std::array<std::uint8_t, 32> device {};
    std::uint8_t flags = 0;

    bool operator==(const Offer&) const = default;
};

std::array<std::uint8_t, kOfferSize> encode(const Offer& offer);

// The offer in data, or nothing: wrong length, magic, version, type, unknown flags, or a nonce,
// account or device id that is all zeros (never made by encode() with real values)
std::optional<Offer> decode(const std::uint8_t* data, std::size_t len);

} // namespace securecall
