// SPDX-License-Identifier: MIT
// Comparing symbols: the cryptography (sas.h), with nettle (X25519, SHA-256, HMAC-SHA256). HKDF
// (RFC 5869) is written out here on HMAC: one block of output per use is all it needs.
#include "sas.h"

#include <nettle/curve25519.h>
#include <nettle/hmac.h>
#include <nettle/sha2.h>

#include <cstring>
#include <string_view>
#include <vector>

namespace securecall::sas {

namespace {

constexpr std::string_view kCommit = "PocketArch SAS v1 commit";
constexpr std::string_view kInfo = "PocketArch SAS v1";
constexpr std::string_view kMac = "PocketArch SAS v1 mac";

using Bytes = std::vector<std::uint8_t>;

void add(Bytes& b, const std::uint8_t* data, std::size_t len)
{
    b.insert(b.end(), data, data + len);
}

void add(Bytes& b, std::string_view s)
{
    add(b, reinterpret_cast<const std::uint8_t*>(s.data()), s.size());
}

template<std::size_t N>
void add(Bytes& b, const std::array<std::uint8_t, N>& a)
{
    add(b, a.data(), a.size());
}

Key hmac(const std::uint8_t* key, std::size_t key_len, const Bytes& data)
{
    hmac_sha256_ctx ctx;
    hmac_sha256_set_key(&ctx, key_len, key);
    hmac_sha256_update(&ctx, data.size(), data.data());
    Key out;
    hmac_sha256_digest(&ctx, out.data());
    return out;
}

// HKDF-SHA256 with an empty salt, one block (32 bytes) of output
Key hkdf(const Key& secret, const Bytes& info)
{
    Key zero {};
    Key prk = hmac(zero.data(), zero.size(), Bytes(secret.begin(), secret.end()));
    Bytes t = info;
    t.push_back(1);
    Key out = hmac(prk.data(), prk.size(), t);
    std::memset(prk.data(), 0, prk.size());
    return out;
}

} // namespace

Key public_key(const Key& secret)
{
    Key pub;
    curve25519_mul_g(pub.data(), secret.data());
    return pub;
}

Key commitment(const Key& pub)
{
    sha256_ctx ctx;
    sha256_init(&ctx);
    sha256_update(&ctx, pub.size(), pub.data());
    sha256_update(&ctx, kCommit.size(), reinterpret_cast<const std::uint8_t*>(kCommit.data()));
    Key out;
    sha256_digest(&ctx, out.data());
    return out;
}

bool shared(const Key& secret, const Key& their_pub, Key& out)
{
    curve25519_mul(out.data(), secret.data(), their_pub.data());
    std::uint8_t any = 0;
    for (auto b : out)
        any |= b;
    return any != 0;
}

Derived derive(const Key& secret_s, const Ids& initiator, const Ids& responder,
               const Key& pub_i, const Key& pub_r)
{
    Bytes info;
    add(info, kInfo);
    add(info, initiator.account);
    add(info, initiator.device);
    add(info, responder.account);
    add(info, responder.device);
    add(info, pub_i);
    add(info, pub_r);

    Derived d;
    Bytes symbols = info;
    add(symbols, std::string_view("symbols"));
    Key bits = hkdf(secret_s, symbols);
    // The first 42 bits, 6 per symbol, most significant first
    std::uint64_t v = 0;
    for (int i = 0; i < 6; i++)
        v = v << 8 | bits[i];
    for (std::size_t i = 0; i < kCount; i++)
        d.symbols[i] = std::uint8_t(v >> (48 - 6 * (i + 1)) & 63);
    Bytes mac = info;
    add(mac, std::string_view("mac"));
    d.mac_key = hkdf(secret_s, mac);
    return d;
}

Key mac(const Key& mac_key, bool initiator, const Ids& own)
{
    Bytes data;
    add(data, kMac);
    data.push_back(initiator ? 'I' : 'R');
    add(data, own.account);
    add(data, own.device);
    return hmac(mac_key.data(), mac_key.size(), data);
}

bool same(const Key& a, const Key& b)
{
    std::uint8_t diff = 0;
    for (std::size_t i = 0; i < a.size(); i++)
        diff |= a[i] ^ b[i];
    return diff == 0;
}

} // namespace securecall::sas
