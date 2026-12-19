// SPDX-License-Identifier: MIT
// The 77-byte offer SMS (offer.h).
#include "offer.h"

#include <algorithm>
#include <cstring>

namespace securecall {

namespace {

constexpr std::size_t kNonceAt = 4;
constexpr std::size_t kTimeAt = 20;
constexpr std::size_t kAccountAt = 24;
constexpr std::size_t kDeviceAt = 44;
constexpr std::size_t kFlagsAt = 76;

template<std::size_t N>
bool all_zero(const std::array<std::uint8_t, N>& a)
{
    return std::all_of(a.begin(), a.end(), [](std::uint8_t b) { return b == 0; });
}

} // namespace

std::array<std::uint8_t, kOfferSize> encode(const Offer& offer)
{
    std::array<std::uint8_t, kOfferSize> out {};
    out[0] = 'P';
    out[1] = 'A';
    out[2] = kOfferVersion;
    out[3] = static_cast<std::uint8_t>(offer.type);
    std::memcpy(&out[kNonceAt], offer.nonce.data(), offer.nonce.size());
    for (int i = 0; i < 4; i++)
        out[kTimeAt + i] = static_cast<std::uint8_t>(offer.time >> (24 - 8 * i));
    std::memcpy(&out[kAccountAt], offer.account.data(), offer.account.size());
    std::memcpy(&out[kDeviceAt], offer.device.data(), offer.device.size());
    out[kFlagsAt] = offer.flags;
    return out;
}

std::optional<Offer> decode(const std::uint8_t* data, std::size_t len)
{
    if (data == nullptr || len != kOfferSize)
        return std::nullopt;
    if (data[0] != 'P' || data[1] != 'A' || data[2] != kOfferVersion)
        return std::nullopt;
    if (data[3] != static_cast<std::uint8_t>(OfferType::Call)
        && data[3] != static_cast<std::uint8_t>(OfferType::Key))
        return std::nullopt;
    if (data[kFlagsAt] & ~kKnownFlags)
        return std::nullopt;

    Offer offer;
    offer.type = static_cast<OfferType>(data[3]);
    std::memcpy(offer.nonce.data(), &data[kNonceAt], offer.nonce.size());
    offer.time = std::uint32_t(data[kTimeAt]) << 24 | std::uint32_t(data[kTimeAt + 1]) << 16
                 | std::uint32_t(data[kTimeAt + 2]) << 8 | data[kTimeAt + 3];
    std::memcpy(offer.account.data(), &data[kAccountAt], offer.account.size());
    std::memcpy(offer.device.data(), &data[kDeviceAt], offer.device.size());
    offer.flags = data[kFlagsAt];

    if (all_zero(offer.nonce) || all_zero(offer.account) || all_zero(offer.device))
        return std::nullopt;
    return offer;
}

} // namespace securecall
