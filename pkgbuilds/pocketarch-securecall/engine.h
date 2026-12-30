// SPDX-License-Identifier: MIT
// The course of an encrypted call between two PocketArch phones (docs/PLAN-E2E-ANRUFE.md,
// "Ablauf"), as a state machine without any I/O: events come in as calls, everything the engine
// wants done goes out through Ports. Time is passed in (Unix seconds), tick() runs the deadlines.
//
// Every mobile call, outgoing or incoming, can carry one encryption attempt:
// - the offering side sends an offer SMS (by itself when dialing, if this SIM, this number and the
//   settings allow it, or when the person taps "Encrypt" in the call) and waits for a Jami call
//   carrying the offer's nonce; it accepts that call and hangs up the mobile one;
// - the offered side holds the offer until its person agrees, then calls over Jami. Once TLS stands
//   with exactly the device of the offer, the encrypted call replaces the mobile one. Not up within
//   5 s: a ringing call is answered after all, and shown as not encrypted.
// If both sides offer at once, the phone with the lower device id stays the offering side, and the
// other one takes its offer.
//
// The sender number of an SMS proves nothing, so what agreeing means depends on the key:
// - the key stored for the number: answering the call is enough, wherever it is answered, and with
//   two offers at once the phone calls by itself, as its person asked already;
// - no key stored: only "Encrypt", tapped during the call. The offer is not shown while the call
//   rings: answering, perhaps on the lock screen or with a headset, says nothing about it, and
//   answers the mobile call. It is shown once the call is up. An offer of our own stays open beside
//   it, so a forged one cannot stand in for the call back of the other phone.
// A first key is stored only once TLS stands with it in such a call, as unverified.
//
// A known number that comes with another key is not encrypted: the engine says so (KeyChanged)
// and goes on only once the person accepts the new key (accept_key()). A key the person marked
// as not trusted is never used. During an encrypted call the two phones can compare symbols
// (sas.h): the messages go over the Jami connection, the result marks the key verified or not
// trusted.
#pragma once

#include "guard.h"
#include "offer.h"
#include "sas.h"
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
    KeyChanged,       // the other side comes with another key than before: not encrypted
                      // until the person accepts it
    KeyOffer,         // someone offers to exchange keys (from Contacts, no call)
    Ended,            // the encrypted call that replaced this one ended
    Untrusted,        // the other side's key is marked as not trusted: not encrypted
    Verified,         // encrypted with a key that was verified (now or before)
    CompareRequest,   // the other side wants to compare symbols
    Symbols,          // the symbols to compare are there (symbols())
    Mismatch,         // the symbols did not match: the key is not trusted from now on
    CompareFailed,    // comparing did not come to an end (no answer, a wrong message)
};

struct Ports {
    virtual ~Ports() = default;
    // Outside world
    virtual Nonce random_nonce() = 0;
    virtual sas::Key random_key() = 0;
    virtual NumberKind kind(const std::string& number) = 0;
    // Whether the number belongs to a contact: the answer comes through Engine::contact()
    virtual void ask_contact(const std::string& number) = 0;
    virtual bool send_offer(const std::string& modem, const std::string& number,
                            const std::array<std::uint8_t, kOfferSize>& sms) = 0;
    // libjami
    virtual void jami_start() = 0;
    virtual void jami_stop() = 0;
    virtual void jami_call(const std::string& account, const std::string& device,
                           const Nonce& nonce, bool relay_only) = 0;
    virtual void jami_accept(const std::string& jami_call) = 0;
    virtual void jami_hangup(const std::string& jami_call) = 0;
    // Gives up the Jami call placed with that nonce, unless it stands already
    virtual void jami_cancel(const Nonce& nonce) = 0;
    // A message to that account over its Jami connection (comparing symbols)
    virtual void jami_send(const std::string& account, const std::string& text) = 0;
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
    static constexpr std::int64_t kConnectWait = 5;      // B lets the mobile call ring this long for it
    // B gives the Jami call this long in all (12 s were measured from a cold start). Until then the
    // other side may take it, and hangs up the mobile call as it does
    static constexpr std::int64_t kGiveUp = 20;
    static constexpr std::int64_t kGoneWait = 3;         // the mobile call ended: Calls waits as long
    static constexpr std::int64_t kSilentFor = 30 * 86400; // a number that never answered
    static constexpr std::int64_t kStopAfter = 30;       // libjami stops this long after the last call
    static constexpr std::int64_t kKeyOfferFor = 86400;  // a key offer stays open this long
    // An offer during a talking call waits this long: the other person may have to notice it first
    static constexpr std::int64_t kCallbackWait = 60;
    static constexpr std::int64_t kContactWait = 3;      // an automatic offer waits for the address book
    static constexpr int kOffersPerCall = 3;             // offer SMS of one mobile call, at most
    static constexpr std::int64_t kStepWait = 30;        // comparing: each message of the exchange
    static constexpr std::int64_t kConfirmWait = 300;    // comparing: the persons read the symbols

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
    // The person takes the other side's new key for this call (KeyChanged); false if there is none
    bool accept_key(const std::string& call, std::int64_t now);
    // Comparing symbols in an encrypted call: start it, then say whether they matched
    bool compare(const std::string& call, std::int64_t now);
    bool confirm(const std::string& call, bool match, std::int64_t now);
    std::optional<sas::Symbols> symbols(const std::string& call) const;
    // The kind of number of a mobile call the engine knows, also one an encrypted call replaced
    std::optional<NumberKind> kind_of(const std::string& call) const;

    // The address book's answer (Ports::ask_contact)
    void contact(const std::string& number, bool yes, std::int64_t now);

    // An offer SMS
    void sms(const std::string& number, const std::uint8_t* data, std::size_t len, std::int64_t now);

    // libjami: a Jami call this side placed has TLS with that device (offered side); a Jami call
    // carrying a nonce arrives (offering side); a Jami call ended
    void jami_connected(const std::string& jami_call, const std::string& account,
                        const std::string& device, std::int64_t now);
    void jami_incoming(const std::string& jami_call, const std::string& account,
                       const std::string& device, const Nonce& nonce, std::int64_t now);
    void jami_ended(const std::string& jami_call, std::int64_t now);
    // A message from that account (comparing symbols)
    void jami_message(const std::string& account, const std::string& text, std::int64_t now);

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
        KeyChanged,  // the other side came with another key: waits for the person
    };
    struct Call {
        std::string number;
        std::string modem;
        bool outgoing = false;
        bool active = false;     // someone answered the mobile call
        bool gone = false;       // the mobile call ended while the Jami call was coming up
        State state = State::Plain;
        bool wanted = false;     // the person asked for it, or a known phone: say if it fails
        int offers = 0;          // offers of ours that went out for this call
        bool open = false;       // our last offer still stands: a Jami call with its nonce is taken
        Nonce nonce {};          // open: our nonce
        std::int64_t wait_until = 0; // open: until when, 0 while nobody answered the mobile call
        bool asked = false;      // the address book was asked about the number
        std::optional<bool> contact; // its answer
        std::int64_t offer_due = 0;  // an automatic offer waits for that answer, at most until then
        Offer offer;             // Offered, Connecting, KeyChanged: theirs
        std::int64_t answer_at = 0; // Connecting: when a mobile call still ringing is answered
        std::int64_t deadline = 0;  // Connecting: when it is given up
        bool late = false;       // Unencrypted: given up for its time only, the Jami call may still stand
        bool accepted = false;   // the person accepted the new key of the offer
        std::string new_account; // KeyChanged on the offering side: what came, hex
        std::string accepted_account; // Offering again after the person accepted that account
    };
    struct Sas {
        enum class Step {
            None,
            Committed, // initiator: the commitment went out, waiting for their key
            Keyed,     // responder: our key went out, waiting for theirs
            Shown,     // the symbols are there, waiting for the persons and the MACs
        } step = Step::None;
        bool initiator = false;
        sas::Key secret {};
        sas::Key pub {};
        sas::Key their_pub {};
        sas::Key commit {};      // responder: the initiator's commitment
        sas::Key mac_key {};
        sas::Symbols symbols {};
        bool confirmed = false;  // our person said they match
        bool have_mac = false;
        sas::Key their_mac {};
        std::int64_t deadline = 0;
    };

    bool may_offer(const Call& c, std::int64_t now);
    void ask(Call& c);
    bool hidden_from(const Call& c) const;
    bool usable(const Call& c, const std::string& account) const;
    bool agreed(const Call& c) const;
    void refused_key(const std::string& id, Call& c, const std::string& account);
    void offer(const std::string& id, Call& c, std::int64_t now);
    bool send(const std::string& id, Call& c, std::int64_t now);
    void take(const std::string& id, Call& c, const Offer& offer);
    void connect(const std::string& id, Call& c, std::int64_t now);
    void fall_back(const std::string& id, Call& c);
    void give_up(const std::string& id, Call& c);
    void encrypted(const std::string& id, const std::string& number);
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
        std::string account; // the other side, as TLS showed it (hex)
        std::string device;
        Sas sas;
    };
    Link* link_of(const std::string& call);
    void show(Link& l);
    void finish(Link& l, std::int64_t now);
    void fail(Link& l, const char* reason);
    std::map<std::string, Link> jami_of_;        // jami call → what it replaced
    std::map<std::string, std::int64_t> key_offers_; // number → when its open key offer expires
    bool jami_running_ = false;
    std::int64_t idle_since_ = 0;
};

std::string hex(const std::uint8_t* data, std::size_t len);

} // namespace securecall
