// SPDX-License-Identifier: MIT
// The gate for incoming offer SMS (guard.h).
#include "guard.h"

namespace securecall {

const char* verdict_name(Verdict v)
{
    switch (v) {
    case Verdict::Accepted: return "accepted";
    case Verdict::Malformed: return "malformed";
    case Verdict::Stale: return "stale";
    case Verdict::Ahead: return "ahead";
    case Verdict::Replayed: return "replayed";
    case Verdict::TooMany: break;
    }
    return "too many";
}

void Guard::forget(std::int64_t now)
{
    for (auto it = per_number_.begin(); it != per_number_.end();) {
        auto& times = it->second;
        while (!times.empty() && times.front() <= now - limits_.per_number_window)
            times.pop_front();
        it = times.empty() ? per_number_.erase(it) : std::next(it);
    }
    while (!in_all_.empty() && in_all_.front() <= now - limits_.in_all_window)
        in_all_.pop_front();
    while (!nonce_times_.empty() && nonce_times_.begin()->first <= now - limits_.nonce_memory) {
        nonces_.erase(nonce_times_.begin()->second);
        nonce_times_.erase(nonce_times_.begin());
    }
}

Verdict Guard::check(const std::string& number, const std::uint8_t* data, std::size_t len,
                     std::int64_t now, Offer* out)
{
    forget(now);

    auto offer = decode(data, len);
    if (!offer)
        return Verdict::Malformed;

    std::int64_t sent = offer->time;
    if (sent < now - limits_.max_age)
        return Verdict::Stale;
    if (sent > now + limits_.max_ahead)
        return Verdict::Ahead;
    if (nonces_.count(offer->nonce))
        return Verdict::Replayed;

    auto found = per_number_.find(number);
    int from_number = found == per_number_.end() ? 0 : int(found->second.size());
    if (from_number >= limits_.per_number || int(in_all_.size()) >= limits_.in_all)
        return Verdict::TooMany;

    per_number_[number].push_back(now);
    in_all_.push_back(now);
    nonces_[offer->nonce] = now;
    nonce_times_.emplace(now, offer->nonce);
    if (out)
        *out = *offer;
    return Verdict::Accepted;
}

} // namespace securecall
