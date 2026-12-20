// SPDX-License-Identifier: MIT
// The course of an encrypted call (engine.h).
#include "engine.h"

#include <algorithm>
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
    if (!pending_.empty() || !jami_of_.empty())
        return true;
    for (const auto& [id, c] : calls_)
        if (c.state == State::Offering || c.state == State::Offered || c.state == State::Connecting)
            return true;
    return false;
}

void Engine::start_jami()
{
    if (!jami_running_) {
        ports_.jami_start();
        jami_running_ = true;
    }
    idle_since_ = 0;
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

// ----- mobile calls -----

void Engine::ringing(const std::string& call, const std::string& number, const std::string& modem,
                     std::int64_t now)
{
    auto& c = calls_[call];
    c.number = number;
    c.modem = modem;
    // An offer that came before its call
    auto p = pending_.find(number);
    if (p == pending_.end())
        return;
    Offer offer = p->second.offer;
    bool fresh = now - p->second.received <= kOfferWait;
    pending_.erase(p);
    if (fresh)
        take(call, c, offer, now);
}

void Engine::dialing(const std::string& call, const std::string& number, const std::string& modem,
                     std::int64_t now)
{
    auto& c = calls_[call];
    c.number = number;
    c.modem = modem;
    c.outgoing = true;
    if (!may_offer(number, modem, now))
        return;
    // A phone known to take encrypted calls: the person learns if it does not work out
    c.wanted = store_.find(number).has_value();
    send(call, c, now);
}

void Engine::active(const std::string& call, std::int64_t now)
{
    auto it = calls_.find(call);
    if (it == calls_.end())
        return;
    auto& c = it->second;
    c.active = true;
    // The other side answered the mobile call: it may still take the offer during the call
    if (c.state == State::Offering && c.wait_until == 0)
        c.wait_until = now + kCallbackWait;
    // The person answered a call that carries an offer, in Calls or with a headset's button:
    // that is the same agreement as answering through the service
    if (!c.outgoing && c.state == State::Offered)
        connect(call, c, now);
}

void Engine::ended(const std::string& call, std::int64_t now)
{
    auto it = calls_.find(call);
    if (it != calls_.end()) {
        auto& c = it->second;
        if (c.state == State::Connecting) {
            // The other side hangs up the mobile call as it accepts the Jami call, and that may
            // be heard of first: the Jami call can still come up
            c.gone = true;
        } else {
            // Nobody called back over Jami: do not ask this number again for a while
            if (c.sent && c.state != State::Encrypted && !store_.find(c.number))
                store_.no_answer(c.number, now + kSilentFor);
            calls_.erase(it);
        }
    }
    maybe_stop(now);
}

// ----- the person -----

void Engine::answer(const std::string& call, std::int64_t now)
{
    auto it = calls_.find(call);
    if (it != calls_.end() && it->second.state == State::Offered)
        connect(call, it->second, now);
}

bool Engine::encrypt(const std::string& call, bool on, std::int64_t now)
{
    auto it = calls_.find(call);
    if (it == calls_.end() || it->second.gone)
        return false;
    auto& c = it->second;
    if (on) {
        switch (c.state) {
        case State::Offering:
        case State::Connecting:
        case State::Encrypted:
            c.wanted = true;
            return true;
        case State::Offered:
            connect(call, c, now);
            return true;
        case State::Plain:
        case State::Unencrypted:
            break;
        }
        c.wanted = true;
        // Only mobile numbers: a landline may read the SMS aloud, a service number ignores it
        if (ports_.kind(c.number) == NumberKind::Mobile && send(call, c, now))
            return true;
        ports_.note(Note::NotPossible, call, c.number);
        return false;
    }
    switch (c.state) {
    case State::Encrypted:
        // The mobile call is gone; back to it only by calling again
        return false;
    case State::Connecting:
        fall_back(call, c);
        break;
    case State::Offering:
    case State::Offered:
        // A Jami call with our nonce is refused from now on; theirs is not placed
        c.state = State::Unencrypted;
        break;
    case State::Plain:
    case State::Unencrypted:
        break;
    }
    c.wanted = false;
    return true;
}

bool Engine::hangup(const std::string& call)
{
    for (const auto& [jami_call, link] : jami_of_)
        if (link.call == call) {
            ports_.jami_hangup(jami_call);
            return true;
        }
    return false;
}

// ----- offers -----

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

bool Engine::send(const std::string& id, Call& c, std::int64_t now)
{
    Offer offer;
    offer.type = OfferType::Call;
    offer.nonce = ports_.random_nonce();
    offer.time = std::uint32_t(now);
    offer.account = self_.account;
    offer.device = self_.device;
    if (hide_ip_ && !ports_.is_contact(c.number))
        offer.flags |= kFlagRelayOnly;

    if (!ports_.send_offer(c.modem, c.number, encode(offer)))
        return false;
    c.state = State::Offering;
    c.sent = true;
    c.nonce = offer.nonce;
    // Before anyone answered, the other side answers the offer as it takes the call
    c.wait_until = c.active ? now + kCallbackWait : 0;
    start_jami();
    ports_.note(Note::Trying, id, c.number);
    return true;
}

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

    // A call offer alone does nothing: it goes to a call with the same number, or waits for one
    for (auto& [id, c] : calls_) {
        if (c.number != number)
            continue;
        switch (c.state) {
        case State::Plain:
        case State::Unencrypted:
            take(id, c, offer, now);
            return;
        case State::Offering:
            // Both sides offered at once: the lower device id stays the offering side, the other
            // one calls, as its person already asked for it
            if (std::lexicographical_compare(self_.device.begin(), self_.device.end(),
                                             offer.device.begin(), offer.device.end()))
                return;
            take(id, c, offer, now);
            connect(id, c, now);
            return;
        case State::Offered:
        case State::Connecting:
        case State::Encrypted:
            // One attempt per call at a time
            refused_++;
            return;
        }
    }
    pending_[number] = {offer, now};
}

void Engine::take(const std::string& id, Call& c, const Offer& offer, std::int64_t now)
{
    (void)now;
    c.state = State::Offered;
    c.offer = offer;
    // libjami starts at once (warm start, M3); it talks to the DHT only, not to the other side
    start_jami();
    ports_.note(Note::OfferForCall, id, c.number);
}

void Engine::connect(const std::string& id, Call& c, std::int64_t now)
{
    c.state = State::Connecting;
    c.deadline = now + kConnectWait;
    bool relay_only = (c.offer.flags & kFlagRelayOnly) || (hide_ip_ && !ports_.is_contact(c.number));
    ports_.jami_call(hex(c.offer.account.data(), c.offer.account.size()),
                     hex(c.offer.device.data(), c.offer.device.size()), c.offer.nonce, relay_only);
    ports_.note(Note::Connecting, id, c.number);
}

void Engine::fall_back(const std::string& id, Call& c)
{
    c.state = State::Unencrypted;
    if (c.gone) {
        ports_.note(Note::Failed, id, c.number);
        return;
    }
    // A ringing call the person answered through the service: answer it on the mobile network
    if (!c.outgoing && !c.active)
        ports_.mobile_answer(id);
    ports_.note(Note::Unencrypted, id, c.number);
}

std::optional<NumberKind> Engine::kind_of(const std::string& call) const
{
    if (auto it = calls_.find(call); it != calls_.end())
        return ports_.kind(it->second.number);
    for (const auto& [jami, link] : jami_of_)
        if (link.call == call)
            return ports_.kind(link.number);
    return std::nullopt;
}

// ----- libjami -----

void Engine::jami_connected(const std::string& jami_call, const std::string& account,
                            const std::string& device, std::int64_t now)
{
    for (auto it = calls_.begin(); it != calls_.end(); ++it) {
        auto& [id, c] = *it;
        if (c.state != State::Connecting
            || hex(c.offer.account.data(), c.offer.account.size()) != account)
            continue;
        // TLS stands with a device: it must be exactly the one the offer named
        if (hex(c.offer.device.data(), c.offer.device.size()) != device) {
            ports_.jami_hangup(jami_call);
            fall_back(id, c);
        } else {
            c.state = State::Encrypted;
            jami_of_[jami_call] = {id, c.number};
            learn(id, c.number, account, device, now);
            ports_.note(Note::Replaced, id, c.number);
        }
        if (c.gone)
            calls_.erase(it);
        return;
    }
    ports_.jami_hangup(jami_call);
}

void Engine::jami_incoming(const std::string& jami_call, const std::string& account,
                           const std::string& device, const Nonce& nonce, std::int64_t now)
{
    // Only a Jami call that carries the nonce of a mobile call still going on to its number
    for (auto& [id, c] : calls_) {
        if (c.state != State::Offering || c.nonce != nonce)
            continue;
        ports_.jami_accept(jami_call);
        ports_.mobile_hangup(id);
        c.state = State::Encrypted;
        jami_of_[jami_call] = {id, c.number};
        learn(id, c.number, account, device, now);
        ports_.note(Note::Replaced, id, c.number);
        return;
    }
    ports_.jami_hangup(jami_call);
}

void Engine::jami_ended(const std::string& jami_call, std::int64_t now)
{
    auto it = jami_of_.find(jami_call);
    if (it != jami_of_.end()) {
        ports_.note(Note::Ended, it->second.call, it->second.number);
        jami_of_.erase(it);
    }
    maybe_stop(now);
}

// ----- both -----

void Engine::learn(const std::string& id, const std::string& number, const std::string& account,
                   const std::string& device, std::int64_t now)
{
    if (store_.learn(number, account, device, Origin::Call, now) == Learned::Changed)
        ports_.note(Note::KeyChanged, id, number);
}

void Engine::tick(std::int64_t now)
{
    for (auto it = pending_.begin(); it != pending_.end();)
        it = now - it->second.received > kOfferWait ? pending_.erase(it) : std::next(it);
    for (auto it = key_offers_.begin(); it != key_offers_.end();)
        it = it->second <= now ? key_offers_.erase(it) : std::next(it);
    for (auto it = calls_.begin(); it != calls_.end();) {
        auto& [id, c] = *it;
        if (c.state == State::Connecting && now >= c.deadline)
            fall_back(id, c);
        if (c.state == State::Offering && c.wait_until != 0 && now >= c.wait_until) {
            // No encrypted call came back: not a PocketArch phone, or its person did not take it
            c.state = State::Unencrypted;
            if (c.wanted)
                ports_.note(Note::NotPossible, id, c.number);
        }
        it = c.gone && c.state != State::Connecting ? calls_.erase(it) : std::next(it);
    }
    maybe_stop(now);
}

} // namespace securecall
