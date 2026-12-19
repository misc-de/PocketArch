// SPDX-License-Identifier: MIT
// The course of an encrypted call (engine.h).
#include "engine.h"

#include <cstdio>

namespace securecall {

std::string hex(const std::uint8_t* data, std::size_t len)
{
    std::string out;
    char b[3];
    for (std::size_t i = 0; i < len; i++) {
        std::snprintf(b, sizeof b, "%02x", data[i]);
        out += b;
    }
    return out;
}

bool Engine::listening() const
{
    if (receive_off_)
        return false;
    for (const auto& [modem, sim] : sims_)
        if (sim.automatic)
            return true;
    return store_.any_key();
}

bool Engine::busy() const
{
    return !pending_.empty() || !incoming_.empty() || !outgoing_.empty() || !jami_of_.empty();
}

void Engine::maybe_stop(std::int64_t now)
{
    if (!jami_running_ || busy()) {
        idle_since_ = 0;
        return;
    }
    if (idle_since_ == 0) {
        idle_since_ = now;
        return;
    }
    if (now - idle_since_ >= kStopAfter) {
        ports_.jami_stop();
        jami_running_ = false;
        idle_since_ = 0;
    }
}

// ----- callee -----

void Engine::sms(const std::string& number, const std::uint8_t* data, std::size_t len,
                 std::int64_t now)
{
    if (!listening())
        return;

    Offer offer;
    if (guard_.check(number, data, len, now, &offer) != Verdict::Accepted) {
        refused_++;
        return;
    }

    if (offer.type == OfferType::Key) {
        // One open key offer per number; nothing starts before the person accepts it
        auto open = key_offers_.find(number);
        if (open != key_offers_.end() && open->second > now) {
            refused_++;
            return;
        }
        key_offers_[number] = now + kKeyOfferFor;
        ports_.note(Note::KeyOffer, "", number);
        return;
    }

    // A call offer alone does nothing: it waits for a ringing call from the same number
    for (auto& [call, from] : ringing_) {
        if (from == number) {
            std::string c = call;
            ringing_.erase(c);
            auto& in = incoming_[c];
            in.number = number;
            in.offer = offer;
            match(c, in, now);
            return;
        }
    }
    pending_[number] = {offer, now};
}

void Engine::ringing(const std::string& call, const std::string& number, std::int64_t now)
{
    auto p = pending_.find(number);
    if (p == pending_.end() || now - p->second.received > kOfferWait) {
        ringing_[call] = number;
        return;
    }
    auto& in = incoming_[call];
    in.number = number;
    in.offer = p->second.offer;
    pending_.erase(p);
    match(call, in, now);
}

void Engine::match(const std::string& call, Incoming& in, std::int64_t now)
{
    in.state = State::Offered;
    // libjami starts while it rings (warm start, M3); it talks to the DHT only, not to the caller
    if (!jami_running_) {
        ports_.jami_start();
        jami_running_ = true;
    }
    idle_since_ = 0;
    ports_.note(Note::OfferForCall, call, in.number);
}

void Engine::answer(const std::string& call, std::int64_t now)
{
    auto it = incoming_.find(call);
    if (it == incoming_.end() || it->second.state != State::Offered)
        return;
    auto& in = it->second;
    in.state = State::Connecting;
    in.deadline = now + kConnectWait;
    bool relay_only = (in.offer.flags & kFlagRelayOnly)
                      || (hide_ip_ && !ports_.is_contact(in.number));
    ports_.jami_call(hex(in.offer.account.data(), in.offer.account.size()),
                     hex(in.offer.device.data(), in.offer.device.size()), in.offer.nonce,
                     relay_only);
    ports_.note(Note::Connecting, call, in.number);
}

void Engine::jami_connected(const std::string& jami_call, const std::string& account,
                            const std::string& device, std::int64_t now)
{
    for (auto& [call, in] : incoming_) {
        if (in.state != State::Connecting
            || hex(in.offer.account.data(), in.offer.account.size()) != account)
            continue;
        // TLS stands with a device: it must be exactly the one the offer named
        if (hex(in.offer.device.data(), in.offer.device.size()) != device) {
            ports_.jami_hangup(jami_call);
            fall_back(call, in);
            return;
        }
        in.state = State::Encrypted;
        jami_of_[jami_call] = call;
        learn(call, in.number, account, device, now);
        ports_.note(Note::Replaced, call, in.number);
        return;
    }
    ports_.jami_hangup(jami_call);
}

void Engine::fall_back(const std::string& call, Incoming& in)
{
    in.state = State::Unencrypted;
    ports_.mobile_answer(call);
    ports_.note(Note::Unencrypted, call, in.number);
}

// ----- caller -----

bool Engine::may_offer(const std::string& number, const std::string& modem, std::int64_t now)
{
    auto sim = sims_.find(modem);
    if (sim == sims_.end() || !sim->second.automatic)
        return false;
    // Never emergency, short and service numbers, never landlines (some read SMS aloud)
    if (ports_.kind(number) != NumberKind::Mobile)
        return false;
    if (store_.find(number))
        return true;
    if (store_.silent(number, now))
        return false;
    return !sim->second.contacts_only || ports_.is_contact(number);
}

void Engine::dialing(const std::string& call, const std::string& number, const std::string& modem,
                     std::int64_t now)
{
    if (!may_offer(number, modem, now))
        return;

    Offer offer;
    offer.type = OfferType::Call;
    offer.nonce = ports_.random_nonce();
    offer.time = std::uint32_t(now);
    offer.account = self_.account;
    offer.device = self_.device;
    if (hide_ip_ && !ports_.is_contact(number))
        offer.flags |= kFlagRelayOnly;

    if (!ports_.send_offer(modem, number, encode(offer)))
        return;
    outgoing_[call] = {number, offer.nonce, false};
    if (!jami_running_) {
        ports_.jami_start();
        jami_running_ = true;
    }
    idle_since_ = 0;
}

void Engine::jami_incoming(const std::string& jami_call, const std::string& account,
                           const std::string& device, const Nonce& nonce, std::int64_t now)
{
    // Only a Jami call that carries the nonce of a mobile call still going on to its number
    for (auto& [call, out] : outgoing_) {
        if (out.encrypted || out.nonce != nonce)
            continue;
        ports_.jami_accept(jami_call);
        ports_.mobile_hangup(call);
        out.encrypted = true;
        jami_of_[jami_call] = call;
        learn(call, out.number, account, device, now);
        ports_.note(Note::Replaced, call, out.number);
        return;
    }
    ports_.jami_hangup(jami_call);
}

// ----- both -----

void Engine::learn(const std::string& call, const std::string& number, const std::string& account,
                   const std::string& device, std::int64_t now)
{
    if (store_.learn(number, account, device, Origin::Call, now) == Learned::Changed)
        ports_.note(Note::KeyChanged, call, number);
}

void Engine::ended(const std::string& call, std::int64_t now)
{
    ringing_.erase(call);
    incoming_.erase(call);
    auto out = outgoing_.find(call);
    if (out != outgoing_.end()) {
        // Nobody called back over Jami: do not ask this number again for a while
        if (!out->second.encrypted && !store_.find(out->second.number))
            store_.no_answer(out->second.number, now + kSilentFor);
        outgoing_.erase(out);
    }
    maybe_stop(now);
}

void Engine::jami_ended(const std::string& jami_call, std::int64_t now)
{
    jami_of_.erase(jami_call);
    maybe_stop(now);
}

void Engine::tick(std::int64_t now)
{
    for (auto it = pending_.begin(); it != pending_.end();)
        it = now - it->second.received > kOfferWait ? pending_.erase(it) : std::next(it);
    for (auto it = key_offers_.begin(); it != key_offers_.end();)
        it = it->second <= now ? key_offers_.erase(it) : std::next(it);
    for (auto& [call, in] : incoming_)
        if (in.state == State::Connecting && now >= in.deadline)
            fall_back(call, in);
    maybe_stop(now);
}

} // namespace securecall
