// SPDX-License-Identifier: MIT
// Comparing symbols (docs/PLAN-E2E-ANRUFE.md, "Symbolvergleich"): the cryptography of the short
// exchange that gives both phones the same 7 symbols if nobody sits between them. Pure functions
// over fixed-size bytes, no I/O; engine.cpp runs the exchange.
//
//   1. the initiator I makes a throwaway key pair eI (X25519) and sends only
//      commitment(eI_pub) = SHA-256(eI_pub || "PocketArch SAS v1 commit")
//   2. the responder R makes eR and sends eR_pub
//   3. I sends eI_pub; R checks it against the commitment, so I could not pick eI to suit eR
//   4. both compute S = X25519(e, their pub) and derive() over S, the account and device ids of
//      both sides as each side sees them, and both public keys: 42 bits make 7 symbols of 64
//   5. once its person says the symbols match, each side sends mac() over its own ids; the
//      other side counts the peer as verified only if that MAC is right
//
// A phone in the middle sees other ids on each side and has to guess 42 bits per attempt.
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

namespace securecall::sas {

using Key = std::array<std::uint8_t, 32>;
constexpr std::size_t kCount = 7;     // symbols shown
constexpr std::size_t kSymbols = 64;  // symbols to pick from (6 bits each)
using Symbols = std::array<std::uint8_t, kCount>;

struct Ids {
    std::array<std::uint8_t, 20> account {};
    std::array<std::uint8_t, 32> device {};
};

// The public key of an X25519 secret (the secret is clamped as RFC 7748 says)
Key public_key(const Key& secret);
Key commitment(const Key& pub);
// The shared secret, false if it came out all zeros (a public key of low order)
bool shared(const Key& secret, const Key& their_pub, Key& out);

struct Derived {
    Symbols symbols {};
    Key mac_key {};
};
Derived derive(const Key& secret_s, const Ids& initiator, const Ids& responder,
               const Key& pub_i, const Key& pub_r);
// What one side sends once its person confirmed: initiator says which side it is
Key mac(const Key& mac_key, bool initiator, const Ids& own);
// Constant time
bool same(const Key& a, const Key& b);

} // namespace securecall::sas
