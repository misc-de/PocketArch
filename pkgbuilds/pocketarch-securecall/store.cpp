// SPDX-License-Identifier: MIT
// The peers' store in SQLite (store.h).
#include "store.h"

#include <sqlite3.h>
#include <stdexcept>

namespace securecall {

namespace {

// A prepared statement that finalizes itself
class Stmt {
public:
    Stmt(sqlite3* db, const char* sql)
    {
        if (sqlite3_prepare_v2(db, sql, -1, &s_, nullptr) != SQLITE_OK)
            throw std::runtime_error(sqlite3_errmsg(db));
    }
    ~Stmt() { sqlite3_finalize(s_); }
    Stmt(const Stmt&) = delete;
    Stmt& operator=(const Stmt&) = delete;

    Stmt& bind(int i, const std::string& v)
    {
        sqlite3_bind_text(s_, i, v.c_str(), -1, SQLITE_TRANSIENT);
        return *this;
    }
    Stmt& bind(int i, std::int64_t v)
    {
        sqlite3_bind_int64(s_, i, v);
        return *this;
    }
    bool row() { return sqlite3_step(s_) == SQLITE_ROW; }
    std::string text(int i) const
    {
        auto t = sqlite3_column_text(s_, i);
        return t ? reinterpret_cast<const char*>(t) : "";
    }
    std::int64_t integer(int i) const { return sqlite3_column_int64(s_, i); }

private:
    sqlite3_stmt* s_ = nullptr;
};

constexpr const char* kColumns =
    "number, account, device, previous_account, origin, trust, verified_at, first_seen, last_seen";

Peer peer_from(const Stmt& s)
{
    Peer p;
    p.number = s.text(0);
    p.account = s.text(1);
    p.device = s.text(2);
    p.previous_account = s.text(3);
    p.origin = Origin(s.integer(4));
    p.trust = Trust(s.integer(5));
    p.verified_at = s.integer(6);
    p.first_seen = s.integer(7);
    p.last_seen = s.integer(8);
    return p;
}

} // namespace

Store::Store(const std::string& path)
{
    if (sqlite3_open(path.c_str(), &db_) != SQLITE_OK) {
        std::string err = db_ ? sqlite3_errmsg(db_) : "out of memory";
        sqlite3_close(db_);
        throw std::runtime_error(err);
    }
    // The destructor does not run when the constructor throws: close the database here then
    try {
        create();
    } catch (...) {
        sqlite3_close(db_);
        throw;
    }
}

void Store::create()
{
    exec("PRAGMA foreign_keys = ON;"
         "CREATE TABLE IF NOT EXISTS peers ("
         " number TEXT PRIMARY KEY, account TEXT NOT NULL, device TEXT NOT NULL,"
         " previous_account TEXT NOT NULL DEFAULT '', origin INTEGER NOT NULL,"
         " trust INTEGER NOT NULL, verified_at INTEGER NOT NULL DEFAULT 0,"
         " first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL);"
         "CREATE TABLE IF NOT EXISTS silent (number TEXT PRIMARY KEY, until INTEGER NOT NULL);");
}

Store::~Store()
{
    sqlite3_close(db_);
}

void Store::exec(const char* sql) const
{
    char* err = nullptr;
    if (sqlite3_exec(db_, sql, nullptr, nullptr, &err) != SQLITE_OK) {
        std::string msg = err ? err : "sqlite";
        sqlite3_free(err);
        throw std::runtime_error(msg);
    }
}

std::optional<Peer> Store::find(const std::string& number) const
{
    Stmt s(db_, (std::string("SELECT ") + kColumns + " FROM peers WHERE number = ?").c_str());
    s.bind(1, number);
    if (!s.row())
        return std::nullopt;
    return peer_from(s);
}

std::vector<Peer> Store::all() const
{
    Stmt s(db_, (std::string("SELECT ") + kColumns + " FROM peers ORDER BY number").c_str());
    std::vector<Peer> out;
    while (s.row())
        out.push_back(peer_from(s));
    return out;
}

bool Store::any_key() const
{
    Stmt s(db_, "SELECT 1 FROM peers LIMIT 1");
    return s.row();
}

Match Store::match(const std::string& number, const std::string& account) const
{
    auto known = find(number);
    if (!known)
        return Match::Unknown;
    if (known->account != account)
        return Match::Other;
    return known->trust == Trust::Untrusted ? Match::Untrusted : Match::Same;
}

Learned Store::learn(const std::string& number, const std::string& account,
                     const std::string& device, Origin origin, std::int64_t now)
{
    auto known = find(number);
    if (!known) {
        Stmt s(db_, "INSERT INTO peers (number, account, device, origin, trust, first_seen,"
                    " last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)");
        s.bind(1, number).bind(2, account).bind(3, device).bind(4, std::int64_t(origin));
        s.bind(5, std::int64_t(Trust::Unverified)).bind(6, now).bind(7, now).row();
        return Learned::New;
    }
    if (known->account == account) {
        // Another device of the same account is the same key: the account signs its devices
        Stmt s(db_, "UPDATE peers SET device = ?, last_seen = ? WHERE number = ?");
        s.bind(1, device).bind(2, now).bind(3, number).row();
        return Learned::Same;
    }
    Stmt s(db_, "UPDATE peers SET previous_account = account, account = ?, device = ?,"
                " origin = ?, trust = ?, verified_at = 0, last_seen = ? WHERE number = ?");
    s.bind(1, account).bind(2, device).bind(3, std::int64_t(origin));
    s.bind(4, std::int64_t(Trust::Changed)).bind(5, now).bind(6, number).row();
    return Learned::Changed;
}

void Store::replace(const std::string& number, const std::string& account,
                    const std::string& device, std::int64_t now)
{
    learn(number, account, device, Origin::Call, now);
}

void Store::put(const std::string& number, const std::string& account, const std::string& device,
                bool verified, std::int64_t now)
{
    Trust trust = verified ? Trust::Verified : Trust::Unverified;
    Stmt s(db_, "INSERT INTO peers (number, account, device, previous_account, origin, trust,"
                " verified_at, first_seen, last_seen) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?)"
                " ON CONFLICT(number) DO UPDATE SET account = excluded.account,"
                " device = excluded.device, previous_account = '', origin = excluded.origin,"
                " trust = excluded.trust, verified_at = excluded.verified_at,"
                " last_seen = excluded.last_seen");
    s.bind(1, number).bind(2, account).bind(3, device).bind(4, std::int64_t(Origin::Stored));
    s.bind(5, std::int64_t(trust)).bind(6, verified ? now : std::int64_t(0)).bind(7, now);
    s.bind(8, now).row();
}

bool Store::verify(const std::string& number, std::int64_t now)
{
    Stmt s(db_, "UPDATE peers SET trust = ?, verified_at = ?, previous_account = ''"
                " WHERE number = ?");
    s.bind(1, std::int64_t(Trust::Verified)).bind(2, now).bind(3, number).row();
    return sqlite3_changes(db_) > 0;
}

bool Store::distrust(const std::string& number)
{
    Stmt s(db_, "UPDATE peers SET trust = ?, verified_at = 0 WHERE number = ?");
    s.bind(1, std::int64_t(Trust::Untrusted)).bind(2, number).row();
    return sqlite3_changes(db_) > 0;
}

bool Store::remove(const std::string& number)
{
    Stmt s(db_, "DELETE FROM peers WHERE number = ?");
    s.bind(1, number).row();
    return sqlite3_changes(db_) > 0;
}

void Store::no_answer(const std::string& number, std::int64_t until)
{
    Stmt s(db_, "INSERT INTO silent (number, until) VALUES (?, ?)"
                " ON CONFLICT(number) DO UPDATE SET until = excluded.until");
    s.bind(1, number).bind(2, until).row();
}

bool Store::silent(const std::string& number, std::int64_t now) const
{
    Stmt s(db_, "SELECT 1 FROM silent WHERE number = ? AND until > ?");
    s.bind(1, number).bind(2, now);
    return s.row();
}

} // namespace securecall
