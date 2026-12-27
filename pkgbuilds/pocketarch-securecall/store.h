// SPDX-License-Identifier: MIT
// What the phone knows about other PocketArch phones, one row per phone number
// (docs/PLAN-E2E-ANRUFE.md, "Speicher je Gegenstelle"): their Jami account and device, where the
// key came from, whether it was verified, and when a number last stayed silent to an offer.
//
// A key is stored only after a TLS connection with exactly that device in a call its person agreed to
// encrypt, never from an SMS alone (the sender number of an SMS proves nothing), or when the person adds it by hand (a QR code of
// the other phone, or its text). A known number that comes with another account is never taken
// on its own: the engine asks match() first and goes on only once the person accepted the new key
// (replace(): the row keeps the new account, marked Changed, with the old one beside it, and any
// earlier verification is void). A key marked Untrusted is not used at all.
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

struct sqlite3;

namespace securecall {

enum class Trust { Unverified = 0, Verified = 1, Changed = 2, Untrusted = 3 };
enum class Origin { Call = 0, Exchange = 1, Stored = 2 };
enum class Learned { New, Same, Changed };
// How an account that comes for a number compares with the stored one
enum class Match { Unknown, Same, Other, Untrusted };

struct Peer {
    std::string number;           // E.164
    std::string account;          // Jami account id, 40 hex digits
    std::string device;           // Jami device id, 64 hex digits
    std::string previous_account; // the account before a change, else empty
    Origin origin = Origin::Call;
    Trust trust = Trust::Unverified;
    std::int64_t verified_at = 0;
    std::int64_t first_seen = 0;
    std::int64_t last_seen = 0;
};

class Store {
public:
    // path ":memory:" for a store that lives only as long as the object
    explicit Store(const std::string& path);
    ~Store();
    Store(const Store&) = delete;
    Store& operator=(const Store&) = delete;

    std::optional<Peer> find(const std::string& number) const;
    std::vector<Peer> all() const;
    bool any_key() const;

    Match match(const std::string& number, const std::string& account) const;
    // After a TLS connection with this device of this account
    Learned learn(const std::string& number, const std::string& account, const std::string& device,
                  Origin origin, std::int64_t now);
    // The person accepted another account for a known number (Changed, not verified)
    void replace(const std::string& number, const std::string& account, const std::string& device,
                 std::int64_t now);
    // The person adds a key by hand; verified if they scanned it from the other phone itself
    void put(const std::string& number, const std::string& account, const std::string& device,
             bool verified, std::int64_t now);
    // The symbols matched (verify) or did not (distrust); false if the number is unknown
    bool verify(const std::string& number, std::int64_t now);
    bool distrust(const std::string& number);
    bool remove(const std::string& number);

    // A number that did not answer an offer is not asked again until then
    void no_answer(const std::string& number, std::int64_t until);
    bool silent(const std::string& number, std::int64_t now) const;

private:
    void create();
    void exec(const char* sql) const;

    sqlite3* db_ = nullptr;
};

} // namespace securecall
