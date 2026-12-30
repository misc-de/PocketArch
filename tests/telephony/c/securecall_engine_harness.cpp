// pocketarch-securecall: the course of an encrypted call (engine.cpp) with the peers' store
// (store.cpp, SQLite in memory) as built. The outside world is a stand-in that prints what the
// engine asks of it, one line each. Commands on stdin, one per line:
//
//   sim MODEM auto|off [contacts]   the setting of a SIM ("contacts": for contacts only)
//   receive on|off, hide on|off      "Receive encrypted calls", "Hide my IP address"
//   books slow                       the address book does not answer by itself any more
//   books NUMBER yes|no NOW          it answers now (otherwise: right after the command)
//   count contacts                   how often it was asked since the last count
//   contact NUMBER, kind NUMBER mobile|fixed|special
//   nonce HEX                        the next random nonce
//   sendfail                         the next offer SMS cannot be sent
//   offer NUMBER NOW TYPE NONCE TIME ACCOUNT DEVICE FLAGS   such an offer SMS arrives
//   sms NUMBER NOW HEX               these bytes arrive as an offer SMS
//   ringing CALL NUMBER NOW [MODEM], active CALL NOW, answer CALL NOW, hangup CALL, ended CALL NOW, tick NOW
//   encrypt CALL on|off NOW                       the person taps "Encrypt"
//   connected JCALL ACCOUNT DEVICE NOW            the Jami call placed has TLS with that device
//   dial CALL NUMBER MODEM NOW                    an outgoing mobile call
//   incoming JCALL ACCOUNT DEVICE NONCE NOW       a Jami call carrying NONCE arrives
//   jended JCALL NOW
//   acceptkey CALL NOW                            the person takes the other side's new key
//   key HEX                                       the next random key (comparing symbols)
//   compare CALL NOW, confirm CALL yes|no NOW, symbols CALL
//   message ACCOUNT NOW TEXT                      a Jami message from ACCOUNT (rest of the line)
//   listening, refused, peer NUMBER, silent NUMBER NOW, all, match NUMBER ACCOUNT
//   learn NUMBER ACCOUNT DEVICE NOW, verify NUMBER NOW, distrust NUMBER, remove NUMBER
//   put NUMBER ACCOUNT DEVICE yes|no NOW          a key added by hand (verified or not)
//   open PATH NUMBER                 open another store in a file and look NUMBER up there
#include "engine.h"
#include "offer.h"
#include "store.h"

#include <exception>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

using namespace securecall;

static std::vector<std::uint8_t> unhex(const std::string& s)
{
    std::vector<std::uint8_t> out;
    for (std::size_t i = 0; i + 1 < s.size(); i += 2)
        out.push_back(std::uint8_t(std::stoul(s.substr(i, 2), nullptr, 16)));
    return out;
}

template<std::size_t N>
static std::array<std::uint8_t, N> fixed(const std::string& s)
{
    std::array<std::uint8_t, N> a {};
    auto v = unhex(s);
    for (std::size_t i = 0; i < N && i < v.size(); i++)
        a[i] = v[i];
    return a;
}

static const char* note_name(Note n)
{
    switch (n) {
    case Note::OfferForCall: return "offer-for-call";
    case Note::Trying: return "trying";
    case Note::Connecting: return "connecting";
    case Note::Replaced: return "replaced";
    case Note::Unencrypted: return "unencrypted";
    case Note::NotPossible: return "not-possible";
    case Note::Failed: return "failed";
    case Note::KeyChanged: return "key-changed";
    case Note::KeyOffer: return "key-offer";
    case Note::Ended: return "ended";
    case Note::Untrusted: return "untrusted";
    case Note::Verified: return "verified";
    case Note::CompareRequest: return "compare-request";
    case Note::Symbols: return "symbols";
    case Note::Mismatch: return "mismatch";
    case Note::CompareFailed: return "compare-failed";
    }
    return "?";
}

static const char* trust_name(Trust t)
{
    switch (t) {
    case Trust::Unverified: return "unverified";
    case Trust::Verified: return "verified";
    case Trust::Changed: return "changed";
    case Trust::Untrusted: return "untrusted";
    }
    return "?";
}

struct FakePorts : Ports {
    Nonce next_nonce {};
    std::set<std::string> contacts;
    std::map<std::string, NumberKind> kinds;
    bool send_fails = false;
    int contacts_asked = 0;
    std::vector<std::string> asked;  // numbers the address book has not answered for

    sas::Key next_key {};

    Nonce random_nonce() override { return next_nonce; }
    sas::Key random_key() override { return next_key; }
    NumberKind kind(const std::string& n) override
    {
        auto k = kinds.find(n);
        return k == kinds.end() ? NumberKind::Mobile : k->second;
    }
    void ask_contact(const std::string& n) override
    {
        contacts_asked++;
        asked.push_back(n);
    }
    bool send_offer(const std::string& modem, const std::string& number,
                    const std::array<std::uint8_t, kOfferSize>& sms) override
    {
        if (send_fails) {
            send_fails = false;
            std::cout << "send " << modem << " " << number << " failed\n";
            return false;
        }
        std::cout << "send " << modem << " " << number << " " << hex(sms.data(), sms.size())
                  << "\n";
        return true;
    }
    void jami_start() override { std::cout << "jami start\n"; }
    void jami_stop() override { std::cout << "jami stop\n"; }
    void jami_call(const std::string& account, const std::string& device, const Nonce& nonce,
                   bool relay_only) override
    {
        std::cout << "jami call " << account << " " << device << " " << hex(nonce.data(), 16)
                  << (relay_only ? " relay" : " direct") << "\n";
    }
    void jami_accept(const std::string& j) override { std::cout << "jami accept " << j << "\n"; }
    void jami_hangup(const std::string& j) override { std::cout << "jami hangup " << j << "\n"; }
    void jami_cancel(const Nonce& n) override
    {
        std::cout << "jami cancel " << hex(n.data(), n.size()) << "\n";
    }
    void jami_send(const std::string& account, const std::string& text) override
    {
        std::cout << "jami send " << account << " " << text << "\n";
    }
    void mobile_answer(const std::string& c) override { std::cout << "mobile answer " << c << "\n"; }
    void mobile_hangup(const std::string& c) override { std::cout << "mobile hangup " << c << "\n"; }
    void note(Note what, const std::string& call, const std::string& number) override
    {
        std::cout << "note " << note_name(what) << " " << (call.empty() ? "-" : call) << " "
                  << number << "\n";
    }
};

int main()
{
    Store store(":memory:");
    FakePorts ports;
    Identity self;
    self.account = fixed<20>("1111111111111111111111111111111111111111");
    self.device = fixed<32>("2222222222222222222222222222222222222222222222222222222222222222");
    Engine engine(ports, store, self);

    std::string line;
    long long last = 0;
    bool slow = false;
    auto books_answer = [&] {
        auto numbers = std::move(ports.asked);
        ports.asked.clear();
        for (const auto& n : numbers)
            engine.contact(n, ports.contacts.count(n) > 0, last);
    };
    while (std::getline(std::cin, line)) {
        // As on the phone the address book answers later, though before anything else happens
        if (!slow)
            books_answer();
        std::istringstream in(line);
        std::string cmd, a, b, c, d;
        long long now = 0;
        in >> cmd;
        if (cmd == "sim") {
            std::string mode, scope;
            in >> a >> mode >> scope;
            engine.set_sim(a, {mode == "auto", scope == "contacts"});
        } else if (cmd == "receive") {
            in >> a;
            engine.set_receive_off(a == "off");
        } else if (cmd == "hide") {
            in >> a;
            engine.set_hide_ip(a == "on");
        } else if (cmd == "books") {
            in >> a >> b >> now;
            if (a == "slow")
                slow = true;
            else
                engine.contact(a, b == "yes", now);
        } else if (cmd == "count") {
            std::cout << "contacts asked " << ports.contacts_asked << "\n";
            ports.contacts_asked = 0;
        } else if (cmd == "contact") {
            in >> a;
            ports.contacts.insert(a);
        } else if (cmd == "kind") {
            in >> a >> b;
            ports.kinds[a] = b == "fixed" ? NumberKind::Fixed
                             : b == "special" ? NumberKind::Special : NumberKind::Mobile;
        } else if (cmd == "nonce") {
            in >> a;
            ports.next_nonce = fixed<16>(a);
        } else if (cmd == "sendfail") {
            ports.send_fails = true;
        } else if (cmd == "offer") {
            unsigned type, flags;
            std::string nonce, account, device;
            Offer o;
            in >> a >> now >> type >> nonce >> o.time >> account >> device >> flags;
            o.type = OfferType(type);
            o.nonce = fixed<16>(nonce);
            o.account = fixed<20>(account);
            o.device = fixed<32>(device);
            o.flags = std::uint8_t(flags);
            auto bytes = encode(o);
            engine.sms(a, bytes.data(), bytes.size(), now);
        } else if (cmd == "sms") {
            in >> a >> now >> b;
            auto bytes = unhex(b);
            engine.sms(a, bytes.data(), bytes.size(), now);
        } else if (cmd == "ringing") {
            in >> a >> b >> now >> c;
            last = now;
            engine.ringing(a, b, c.empty() ? "/ril_0" : c, now);
        } else if (cmd == "active") {
            in >> a >> now;
            engine.active(a, now);
        } else if (cmd == "encrypt") {
            in >> a >> b >> now;
            bool done = engine.encrypt(a, b == "on", now);
            std::cout << "encrypt " << (done ? "yes" : "no") << "\n";
        } else if (cmd == "hangup") {
            in >> a;
            bool done = engine.hangup(a);
            std::cout << "hangup " << (done ? "yes" : "no") << "\n";
        } else if (cmd == "answer") {
            in >> a >> now;
            engine.answer(a, now);
        } else if (cmd == "ended") {
            in >> a >> now;
            engine.ended(a, now);
        } else if (cmd == "tick") {
            in >> now;
            engine.tick(now);
        } else if (cmd == "connected") {
            in >> a >> b >> c >> now;
            engine.jami_connected(a, b, c, now);
        } else if (cmd == "dial") {
            in >> a >> b >> c >> now;
            last = now;
            engine.dialing(a, b, c, now);
        } else if (cmd == "incoming") {
            in >> a >> b >> c >> d >> now;
            engine.jami_incoming(a, b, c, fixed<16>(d), now);
        } else if (cmd == "jended") {
            in >> a >> now;
            engine.jami_ended(a, now);
        } else if (cmd == "acceptkey") {
            in >> a >> now;
            bool done = engine.accept_key(a, now);
            std::cout << "accept " << (done ? "yes" : "no") << "\n";
        } else if (cmd == "key") {
            in >> a;
            ports.next_key = fixed<32>(a);
        } else if (cmd == "compare") {
            in >> a >> now;
            bool done = engine.compare(a, now);
            std::cout << "compare " << (done ? "yes" : "no") << "\n";
        } else if (cmd == "confirm") {
            in >> a >> b >> now;
            bool done = engine.confirm(a, b == "yes", now);
            std::cout << "confirm " << (done ? "yes" : "no") << "\n";
        } else if (cmd == "symbols") {
            in >> a;
            auto sym = engine.symbols(a);
            std::cout << "symbols";
            if (!sym)
                std::cout << " none";
            else
                for (auto v : *sym)
                    std::cout << " " << int(v);
            std::cout << "\n";
        } else if (cmd == "message") {
            in >> a >> now;
            std::string text;
            std::getline(in, text);
            engine.jami_message(a, text.empty() ? text : text.substr(1), now);
        } else if (cmd == "match") {
            in >> a >> b;
            auto m = store.match(a, b);
            std::cout << "match " << (m == Match::Unknown ? "unknown" : m == Match::Same ? "same"
                                      : m == Match::Other ? "other" : "untrusted") << "\n";
        } else if (cmd == "put") {
            in >> a >> b >> c >> d >> now;
            store.put(a, b, c, d == "yes", now);
        } else if (cmd == "listening") {
            std::cout << (engine.listening() ? "listening" : "not listening") << "\n";
        } else if (cmd == "refused") {
            std::cout << "refused " << engine.refused() << "\n";
        } else if (cmd == "peer") {
            in >> a;
            auto p = store.find(a);
            if (!p)
                std::cout << "peer " << a << " unknown\n";
            else
                std::cout << "peer " << p->number << " " << p->account << " " << p->device << " "
                          << trust_name(p->trust) << " origin " << int(p->origin)
                          << " previous " << (p->previous_account.empty() ? "-" : p->previous_account)
                          << " verified " << p->verified_at << " seen " << p->first_seen << "-"
                          << p->last_seen << "\n";
        } else if (cmd == "all") {
            for (const auto& p : store.all())
                std::cout << "row " << p.number << " " << trust_name(p.trust) << "\n";
            std::cout << "any key " << (store.any_key() ? "yes" : "no") << "\n";
        } else if (cmd == "silent") {
            in >> a >> now;
            std::cout << (store.silent(a, now) ? "silent" : "not silent") << "\n";
        } else if (cmd == "learn") {
            in >> a >> b >> c >> now;
            auto r = store.learn(a, b, c, Origin::Stored, now);
            std::cout << "learned " << (r == Learned::New ? "new" : r == Learned::Same ? "same" : "changed")
                      << "\n";
        } else if (cmd == "verify") {
            in >> a >> now;
            std::cout << (store.verify(a, now) ? "verified" : "no such peer") << "\n";
        } else if (cmd == "distrust") {
            in >> a;
            std::cout << (store.distrust(a) ? "distrusted" : "no such peer") << "\n";
        } else if (cmd == "open") {
            // A store in a file: what goes wrong is an exception with SQLite's message
            in >> a >> b;
            try {
                Store other(a);
                other.find(b);
                std::cout << "opened\n";
            } catch (const std::exception& e) {
                std::cout << "error: " << e.what() << "\n";
            }
        } else if (cmd == "remove") {
            in >> a;
            std::cout << (store.remove(a) ? "removed" : "no such peer") << "\n";
        } else {
            std::cout << "unknown " << cmd << "\n";
        }
        std::cout.flush();
    }
    if (!slow)
        books_answer();
    return 0;
}
