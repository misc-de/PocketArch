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

namespace {

template<std::size_t N>
bool unhex(const std::string& s, std::array<std::uint8_t, N>& out)
{
    if (s.size() != 2 * N)
        return false;
    for (std::size_t i = 0; i < N; i++) {
        auto digit = [](char c) {
            return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
        };
        int hi = digit(s[2 * i]), lo = digit(s[2 * i + 1]);
        if (hi < 0 || lo < 0)
            return false;
        out[i] = std::uint8_t(hi << 4 | lo);
    }
    return true;
}

template<std::size_t N>
std::string hexof(const std::array<std::uint8_t, N>& a)
{
    return hex(a.data(), a.size());
}

bool untrusted(const Store& store, const std::string& number)
{
    auto p = store.find(number);
    return p && p->trust == Trust::Untrusted;
}

} // namespace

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
        case State::KeyChanged:
            // Only accept_key() takes the new key
            ports_.note(Note::KeyChanged, call, c.number);
            return false;
        case State::Plain:
        case State::Unencrypted:
            break;
        }
        if (untrusted(store_, c.number)) {
            ports_.note(Note::Untrusted, call, c.number);
            return false;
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
    case State::KeyChanged:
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
    if (auto p = store_.find(number))
        return p->trust != Trust::Untrusted;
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
            if (c.state == State::Offered)
                connect(id, c, now);
            return;
        case State::Offered:
        case State::Connecting:
        case State::Encrypted:
        case State::KeyChanged:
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
    c.offer = offer;
    switch (store_.match(c.number, hexof(offer.account))) {
    case Match::Untrusted:
        c.state = State::Unencrypted;
        ports_.note(Note::Untrusted, id, c.number);
        return;
    case Match::Other:
        // Not on its own: the person decides (accept_key)
        c.state = State::KeyChanged;
        ports_.note(Note::KeyChanged, id, c.number);
        return;
    case Match::Unknown:
    case Match::Same:
        break;
    }
    c.state = State::Offered;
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
            jami_of_[jami_call] = {id, c.number, account, device, {}};
            if (c.accepted)
                store_.replace(c.number, account, device, now);
            else
                learn(id, c.number, account, device, now);
            encrypted(id, c.number);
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
        if (account == c.accepted_account) {
            // The new key the person accepted for this call
            store_.replace(c.number, account, device, now);
        } else {
            switch (store_.match(c.number, account)) {
            case Match::Untrusted:
                ports_.jami_hangup(jami_call);
                c.state = State::Unencrypted;
                ports_.note(Note::Untrusted, id, c.number);
                return;
            case Match::Other:
                ports_.jami_hangup(jami_call);
                c.state = State::KeyChanged;
                c.new_account = account;
                c.new_device = device;
                ports_.note(Note::KeyChanged, id, c.number);
                return;
            case Match::Unknown:
            case Match::Same:
                learn(id, c.number, account, device, now);
                break;
            }
        }
        ports_.jami_accept(jami_call);
        ports_.mobile_hangup(id);
        c.state = State::Encrypted;
        jami_of_[jami_call] = {id, c.number, account, device, {}};
        encrypted(id, c.number);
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

void Engine::encrypted(const std::string& id, const std::string& number)
{
    ports_.note(Note::Replaced, id, number);
    if (auto p = store_.find(number); p && p->trust == Trust::Verified)
        ports_.note(Note::Verified, id, number);
}

bool Engine::accept_key(const std::string& call, std::int64_t now)
{
    auto it = calls_.find(call);
    if (it == calls_.end() || it->second.state != State::KeyChanged || it->second.gone)
        return false;
    auto& c = it->second;
    c.wanted = true;
    if (!c.new_account.empty()) {
        // The offering side: the Jami call with the new key was refused, so offer once more
        // and take exactly that account when it calls back
        c.accepted_account = c.new_account;
        c.new_account.clear();
        c.new_device.clear();
        c.state = State::Plain;
        if (send(call, c, now))
            return true;
        ports_.note(Note::NotPossible, call, c.number);
        return false;
    }
    // The offered side: the offer still stands; the key is stored once TLS stands with it
    c.accepted = true;
    c.state = State::Offered;
    start_jami();
    if (c.active)
        connect(call, c, now);
    else
        ports_.note(Note::OfferForCall, call, c.number);
    return true;
}

// ----- comparing symbols -----

Engine::Link* Engine::link_of(const std::string& call)
{
    for (auto& [jami_call, link] : jami_of_)
        if (link.call == call)
            return &link;
    return nullptr;
}

bool Engine::compare(const std::string& call, std::int64_t now)
{
    Link* l = link_of(call);
    if (!l)
        return false;
    auto& s = l->sas;
    if (s.step != Sas::Step::None)
        return true;
    s = {};
    s.initiator = true;
    s.secret = ports_.random_key();
    s.pub = sas::public_key(s.secret);
    s.step = Sas::Step::Committed;
    s.deadline = now + kStepWait;
    ports_.jami_send(l->account, "commit " + hexof(sas::commitment(s.pub)));
    return true;
}

bool Engine::confirm(const std::string& call, bool match, std::int64_t now)
{
    Link* l = link_of(call);
    if (!l || l->sas.step != Sas::Step::Shown)
        return false;
    auto& s = l->sas;
    if (!match) {
        ports_.jami_send(l->account, "cancel mismatch");
        store_.distrust(l->number);
        ports_.note(Note::Mismatch, l->call, l->number);
        s = {};
        return true;
    }
    if (s.confirmed)
        return true;
    s.confirmed = true;
    sas::Ids self {self_.account, self_.device};
    ports_.jami_send(l->account, "mac " + hexof(sas::mac(s.mac_key, s.initiator, self)));
    if (s.have_mac)
        finish(*l, now);
    return true;
}

std::optional<sas::Symbols> Engine::symbols(const std::string& call) const
{
    for (const auto& [jami_call, link] : jami_of_)
        if (link.call == call && link.sas.step == Sas::Step::Shown)
            return link.sas.symbols;
    return std::nullopt;
}

void Engine::fail(Link& l, const char* reason)
{
    ports_.jami_send(l.account, std::string("cancel ") + reason);
    ports_.note(Note::CompareFailed, l.call, l.number);
    l.sas = {};
}

void Engine::show(Link& l)
{
    auto& s = l.sas;
    sas::Ids self {self_.account, self_.device}, peer;
    sas::Key secret;
    if (!unhex(l.account, peer.account) || !unhex(l.device, peer.device)
        || !sas::shared(s.secret, s.their_pub, secret)) {
        fail(l, "error");
        return;
    }
    auto d = s.initiator ? sas::derive(secret, self, peer, s.pub, s.their_pub)
                         : sas::derive(secret, peer, self, s.their_pub, s.pub);
    secret.fill(0);
    s.secret.fill(0);
    s.symbols = d.symbols;
    s.mac_key = d.mac_key;
    s.step = Sas::Step::Shown;
    s.deadline = 0;
    ports_.note(Note::Symbols, l.call, l.number);
}

void Engine::finish(Link& l, std::int64_t now)
{
    auto& s = l.sas;
    sas::Ids peer;
    bool ok = unhex(l.account, peer.account) && unhex(l.device, peer.device)
              && sas::same(s.their_mac, sas::mac(s.mac_key, !s.initiator, peer));
    if (!ok) {
        fail(l, "error");
        return;
    }
    store_.verify(l.number, now);
    ports_.note(Note::Verified, l.call, l.number);
    l.sas = {};
}

void Engine::jami_message(const std::string& account, const std::string& text, std::int64_t now)
{
    Link* l = nullptr;
    for (auto& [jami_call, link] : jami_of_)
        if (link.account == account)
            l = &link;
    if (!l)
        return;
    auto& s = l->sas;
    auto space = text.find(' ');
    std::string kind = text.substr(0, space);
    std::string value = space == std::string::npos ? "" : text.substr(space + 1);

    if (kind == "cancel") {
        if (s.step == Sas::Step::None)
            return;
        if (value == "mismatch") {
            // Their person saw other symbols: nobody can tell which side is in the middle
            store_.distrust(l->number);
            ports_.note(Note::Mismatch, l->call, l->number);
        } else {
            ports_.note(Note::CompareFailed, l->call, l->number);
        }
        s = {};
        return;
    }
    sas::Key v;
    if (!unhex(value, v)) {
        if (s.step != Sas::Step::None)
            fail(*l, "error");
        return;
    }
    if (kind == "commit") {
        if (s.step == Sas::Step::Committed && s.initiator) {
            // Both started at once: the lower device id stays the initiator
            if (hex(self_.device.data(), self_.device.size()) < l->device)
                return;
        } else if (s.step != Sas::Step::None) {
            fail(*l, "error");
            return;
        }
        s = {};
        s.commit = v;
        s.secret = ports_.random_key();
        s.pub = sas::public_key(s.secret);
        s.step = Sas::Step::Keyed;
        s.deadline = now + kStepWait;
        ports_.jami_send(l->account, "key " + hexof(s.pub));
        ports_.note(Note::CompareRequest, l->call, l->number);
    } else if (kind == "key" && s.step == Sas::Step::Committed) {
        s.their_pub = v;
        ports_.jami_send(l->account, "reveal " + hexof(s.pub));
        show(*l);
        if (l->sas.step == Sas::Step::Shown)
            l->sas.deadline = now + kConfirmWait;
    } else if (kind == "reveal" && s.step == Sas::Step::Keyed) {
        if (!sas::same(sas::commitment(v), s.commit)) {
            fail(*l, "error");
            return;
        }
        s.their_pub = v;
        show(*l);
        if (l->sas.step == Sas::Step::Shown)
            l->sas.deadline = now + kConfirmWait;
    } else if (kind == "mac" && (s.step == Sas::Step::Shown || s.step == Sas::Step::Keyed)
               && !s.have_mac) {
        // It may overtake the reveal: kept until the symbols are there
        s.their_mac = v;
        s.have_mac = true;
        if (s.step == Sas::Step::Shown && s.confirmed)
            finish(*l, now);
    } else if (s.step != Sas::Step::None) {
        fail(*l, "error");
    }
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
    for (auto& [jami_call, link] : jami_of_)
        if (link.sas.step != Sas::Step::None && link.sas.deadline != 0 && now >= link.sas.deadline)
            fail(link, "timeout");
    maybe_stop(now);
}

} // namespace securecall
