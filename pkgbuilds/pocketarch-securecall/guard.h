// SPDX-License-Identifier: MIT
// The gate every incoming offer SMS passes before the service does anything with it
// (docs/PLAN-E2E-ANRUFE.md, "Angriffsfläche der SMS-Weiche"): the strict format (offer.h), the
// time window, a nonce seen before, and a limit per number and in all. What does not pass causes
// no reaction at all; the caller only counts it. Memory stays bounded: only accepted offers are
// remembered, and only for as long as a limit needs them.
#pragma once

#include "offer.h"

#include <array>
#include <cstdint>
#include <deque>
#include <map>
#include <set>
#include <string>

namespace securecall {

struct Limits {
    std::int64_t max_age = 300;         // seconds an offer may be old
    std::int64_t max_ahead = 60;        // seconds the sender's clock may be ahead of ours
    int per_number = 3;                 // offers from one number ...
    std::int64_t per_number_window = 600; // ... in this many seconds
    int in_all = 20;                    // offers from all numbers ...
    std::int64_t in_all_window = 3600;  // ... in this many seconds
    std::int64_t nonce_memory = 600;    // seconds a nonce is remembered
};

enum class Verdict {
    Accepted,
    Malformed,  // not the offer format
    Stale,      // older than max_age
    Ahead,      // further ahead than max_ahead: the time is not the sender's real clock
    Replayed,   // a nonce already seen
    TooMany,    // over the limit for this number or in all
};

const char* verdict_name(Verdict v);

class Guard {
public:
    explicit Guard(Limits limits = {}) : limits_(limits) {}

    // number: the sender as the network gave it; now: Unix seconds. out gets the offer when
    // the verdict is Accepted.
    Verdict check(const std::string& number, const std::uint8_t* data, std::size_t len,
                  std::int64_t now, Offer* out);

    // How many numbers and nonces are remembered (for tests: memory stays bounded)
    std::size_t numbers_remembered() const { return per_number_.size(); }
    std::size_t nonces_remembered() const { return nonces_.size(); }

private:
    using Nonce = std::array<std::uint8_t, 16>;

    void forget(std::int64_t now);

    Limits limits_;
    std::map<std::string, std::deque<std::int64_t>> per_number_;
    std::deque<std::int64_t> in_all_;
    std::map<Nonce, std::int64_t> nonces_;
    std::multimap<std::int64_t, Nonce> nonce_times_;
};

} // namespace securecall
