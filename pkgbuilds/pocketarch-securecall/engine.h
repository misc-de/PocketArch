// SPDX-License-Identifier: MIT
// The course of an encrypted call between two PocketArch phones (docs/PLAN-E2E-ANRUFE.md,
// "Ablauf"), as a state machine without any I/O: events come in as calls, everything the engine
// wants done goes out through Ports. Time is passed in (Unix seconds), tick() runs the deadlines.
//
// Caller A: an outgoing mobile call → one offer SMS (if this SIM, this number and the settings
// allow it) and libjami starts → B calls back over Jami carrying the nonce → A accepts, hangs up
// the mobile call, and the Jami call replaces it.
// Callee B: an offer SMS and a ringing call from the same number → libjami starts (only the DHT,
// nothing towards A) → the person answers → B calls A over Jami → once TLS stands with exactly
// the device of the offer, the encrypted call replaces the mobile one. Not up within 5 s: the
// mobile call is answered after all, and shown as not encrypted.
#pragma once

#include "guard.h"
#include "offer.h"
#include "store.h"

#include <array>
#include <cstdint>
#include <map>
#include <string>

namespace securecall {

using Nonce = std::array<std::uint8_t, 16>;

enum class NumberKind { Mobile, Fixed, Special };

// What the engine tells Calls and Contacts (through the service's D-Bus interface)
enum class Note {
    OfferForCall,     // a ringing call can be answered encrypted
    Connecting,       // the person answered, the encrypted call is being set up
    Replaced,         // the encrypted call replaces the mobile one
    Unencrypted,      // it did not work out: the mobile call goes on unencrypted
    KeyChanged,       // the other side comes with another key than before
    KeyOffer,         // someone offers to exchange keys (from Contacts, no call)
};

struct Ports {
    virtual ~Ports() = default;
    // Outside world
    virtual Nonce random_nonce() = 0;
    virtual NumberKind kind(const std::string& number) = 0;
    virtual bool is_contact(const std::string& number) = 0;
    virtual bool send_offer(const std::string& modem, const std::string& number,
                            const std::array<std::uint8_t, kOfferSize>& sms) = 0;
    // libjami
    virtual void jami_start() = 0;
    virtual void jami_stop() = 0;
    virtual void jami_call(const std::string& account, const std::string& device,
                           const Nonce& nonce, bool relay_only) = 0;
    virtual void jami_accept(const std::string& jami_call) = 0;
    virtual void jami_hangup(const std::string& jami_call) = 0;
    // The mobile call (ModemManager)
    virtual void mobile_answer(const std::string& call) = 0;
    virtual void mobile_hangup(const std::string& call) = 0;
    // Calls and Contacts
    virtual void note(Note what, const std::string& call, const std::string& number) = 0;
};

struct Identity {
    std::array<std::uint8_t, 20> account {};
    std::array<std::uint8_t, 32> device {};
};

struct SimSetting {
    bool automatic = false;      // "Try encrypted calls automatically", off by default
    bool contacts_only = false;  // "For": contacts only
};

class Engine {
public:
    static constexpr std::int64_t kOfferWait = 60;       // an offer waits this long for its call
    static constexpr std::int64_t kConnectWait = 5;      // B gives the Jami call this long
    static constexpr std::int64_t kSilentFor = 30 * 86400; // a number that never answered
    static constexpr std::int64_t kStopAfter = 30;       // libjami stops this long after the last call
    static constexpr std::int64_t kKeyOfferFor = 86400;  // a key offer stays open this long

    Engine(Ports& ports, Store& store, Identity self) : ports_(ports), store_(store), self_(self) {}

    void set_sim(const std::string& modem, SimSetting setting) { sims_[modem] = setting; }
    void set_receive_off(bool off) { receive_off_ = off; }
    void set_hide_ip(bool hide) { hide_ip_ = hide; }

    // Whether the service listens for offers at all: only while the feature is in use
    bool listening() const;

    // Callee side
    void sms(const std::string& number, const std::uint8_t* data, std::size_t len, std::int64_t now);
    void ringing(const std::string& call, const std::string& number, std::int64_t now);
    void answer(const std::string& call, std::int64_t now);
    void jami_connected(const std::string& jami_call, const std::string& account,
                        const std::string& device, std::int64_t now);

    // Caller side
    void dialing(const std::string& call, const std::string& number, const std::string& modem,
                 std::int64_t now);
    void jami_incoming(const std::string& jami_call, const std::string& account,
                       const std::string& device, const Nonce& nonce, std::int64_t now);

    // Both
    void ended(const std::string& call, std::int64_t now);
    void jami_ended(const std::string& jami_call, std::int64_t now);
    void tick(std::int64_t now);

    // What the gate refused since the last call (the service logs it once a minute)
    int refused() { int n = refused_; refused_ = 0; return n; }

private:
    struct Pending {
        Offer offer;
        std::int64_t received;
    };
    enum class State { Offered, Connecting, Encrypted, Unencrypted };
    struct Incoming {
        std::string number;
        Offer offer;
        State state = State::Offered;
        std::int64_t deadline = 0;
    };
    struct Outgoing {
        std::string number;
        Nonce nonce;
        bool encrypted = false;
    };

    bool may_offer(const std::string& number, const std::string& modem, std::int64_t now);
    void match(const std::string& call, Incoming& in, std::int64_t now);
    void fall_back(const std::string& call, Incoming& in);
    void learn(const std::string& call, const std::string& number, const std::string& account,
               const std::string& device, std::int64_t now);
    void maybe_stop(std::int64_t now);
    bool busy() const;

    Ports& ports_;
    Store& store_;
    Identity self_;
    Guard guard_;
    std::map<std::string, SimSetting> sims_;
    bool receive_off_ = false;
    bool hide_ip_ = true;
    int refused_ = 0;

    std::map<std::string, Pending> pending_;     // number → offer waiting for its call
    std::map<std::string, std::string> ringing_; // call → number, ringing without offer yet
    std::map<std::string, Incoming> incoming_;   // call → callee state
    std::map<std::string, Outgoing> outgoing_;   // call → caller state
    std::map<std::string, std::string> jami_of_; // jami call → mobile call
    std::map<std::string, std::int64_t> key_offers_; // number → when its open key offer expires
    bool jami_running_ = false;
    std::int64_t idle_since_ = 0;
};

std::string hex(const std::uint8_t* data, std::size_t len);

} // namespace securecall
