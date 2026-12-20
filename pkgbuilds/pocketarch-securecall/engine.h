// SPDX-License-Identifier: MIT
// The course of an encrypted call between two PocketArch phones (docs/PLAN-E2E-ANRUFE.md,
// "Ablauf"), as a state machine without any I/O: events come in as calls, everything the engine
// wants done goes out through Ports. Time is passed in (Unix seconds), tick() runs the deadlines.
//
// Every mobile call, outgoing or incoming, can carry one encryption attempt:
// - the offering side sends an offer SMS (by itself when dialing, if this SIM, this number and the
//   settings allow it, or when the person taps "Encrypt" in the call) and waits for a Jami call
//   carrying the offer's nonce; it accepts that call and hangs up the mobile one;
// - the offered side holds the offer until its person agrees (answers the ringing call, or taps
//   "Encrypt" during the call; answering the call anywhere else counts as well), then calls over
//   Jami. Once TLS stands with exactly the device of
//   the offer, the encrypted call replaces the mobile one. Not up within 5 s: a ringing call is
//   answered after all, and shown as not encrypted.
// If both sides offer at once, the phone with the lower device id stays the offering side.
#pragma once

#include "guard.h"
#include "offer.h"
#include "store.h"

#include <array>
#include <cstdint>
#include <map>
#include <optional>
#include <string>

namespace securecall {

using Nonce = std::array<std::uint8_t, 16>;

enum class NumberKind { Mobile, Fixed, Special };

// What the engine tells Calls and Contacts (through the service's D-Bus interface)
enum class Note {
    OfferForCall,     // the other side offers to encrypt this call: answer or "Encrypt" takes it
    Trying,           // this side offered: waiting for the other side's encrypted call
    Connecting,       // the person agreed, the encrypted call is being set up
    Replaced,         // the encrypted call replaces the mobile one
    Unencrypted,      // it did not work out: the mobile call goes on unencrypted
    NotPossible,      // asked for, but the other side never called back encrypted
    Failed,           // the mobile call is gone and the encrypted one did not come up
    KeyChanged,       // the other side comes with another key than before
    KeyOffer,         // someone offers to exchange keys (from Contacts, no call)
    Ended,            // the encrypted call that replaced this one ended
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
    static constexpr std::int64_t kCallbackWait = 20;    // an offer during a talking call waits this long

    Engine(Ports& ports, Store& store, Identity self) : ports_(ports), store_(store), self_(self) {}

    void set_sim(const std::string& modem, SimSetting setting) { sims_[modem] = setting; }
    void set_receive_off(bool off) { receive_off_ = off; }
    void set_hide_ip(bool hide) { hide_ip_ = hide; }

    // Whether the service listens for offers at all: only while the feature is in use
    bool listening() const;

    // Mobile calls (ModemManager): one coming in rings, one going out is dialed; both become
    // active once someone answers, and end
    void ringing(const std::string& call, const std::string& number, const std::string& modem,
                 std::int64_t now);
    void dialing(const std::string& call, const std::string& number, const std::string& modem,
                 std::int64_t now);
    void active(const std::string& call, std::int64_t now);
    void ended(const std::string& call, std::int64_t now);

    // The person: answers a ringing call through the service (it carries an offer), or taps
    // "Encrypt" in a call. encrypt() is false if that cannot be done (Calls says why from the
    // note, or because an encrypted call cannot go back to the mobile network).
    void answer(const std::string& call, std::int64_t now);
    bool encrypt(const std::string& call, bool on, std::int64_t now);
    // Hangs up the encrypted call that replaced this mobile call; false if there is none
    bool hangup(const std::string& call);
    // The kind of number of a mobile call the engine knows, also one an encrypted call replaced
    std::optional<NumberKind> kind_of(const std::string& call) const;

    // An offer SMS
    void sms(const std::string& number, const std::uint8_t* data, std::size_t len, std::int64_t now);

    // libjami: a Jami call this side placed has TLS with that device (offered side); a Jami call
    // carrying a nonce arrives (offering side); a Jami call ended
    void jami_connected(const std::string& jami_call, const std::string& account,
                        const std::string& device, std::int64_t now);
    void jami_incoming(const std::string& jami_call, const std::string& account,
                       const std::string& device, const Nonce& nonce, std::int64_t now);
    void jami_ended(const std::string& jami_call, std::int64_t now);

    void tick(std::int64_t now);

    // What the gate refused since the last call (the service logs it once a minute)
    int refused() { int n = refused_; refused_ = 0; return n; }

private:
    struct Pending {
        Offer offer;
        std::int64_t received;
    };
    enum class State {
        Plain,       // nothing tried (yet)
        Offering,    // our offer went out, waiting for a Jami call with its nonce
        Offered,     // an offer came in, waiting for the person
        Connecting,  // we call over Jami
        Encrypted,   // the Jami call replaced the mobile one
        Unencrypted, // given up or declined: stays a mobile call
    };
    struct Call {
        std::string number;
        std::string modem;
        bool outgoing = false;
        bool active = false;     // someone answered the mobile call
        bool gone = false;       // the mobile call ended while the Jami call was coming up
        State state = State::Plain;
        bool wanted = false;     // the person asked for it, or a known phone: say if it fails
        bool sent = false;       // an offer of ours went out for this call
        Nonce nonce {};          // Offering: our nonce
        std::int64_t wait_until = 0;
        Offer offer;             // Offered, Connecting: theirs
        std::int64_t deadline = 0;
    };

    bool may_offer(const std::string& number, const std::string& modem, std::int64_t now);
    bool send(const std::string& id, Call& c, std::int64_t now);
    void take(const std::string& id, Call& c, const Offer& offer, std::int64_t now);
    void connect(const std::string& id, Call& c, std::int64_t now);
    void fall_back(const std::string& id, Call& c);
    void learn(const std::string& id, const std::string& number, const std::string& account,
               const std::string& device, std::int64_t now);
    void start_jami();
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
    std::map<std::string, Call> calls_;          // mobile call → its attempt
    struct Link {
        std::string call;    // the mobile call it replaced
        std::string number;
    };
    std::map<std::string, Link> jami_of_;        // jami call → what it replaced
    std::map<std::string, std::int64_t> key_offers_; // number → when its open key offer expires
    bool jami_running_ = false;
    std::int64_t idle_since_ = 0;
};

std::string hex(const std::uint8_t* data, std::size_t len);

} // namespace securecall
