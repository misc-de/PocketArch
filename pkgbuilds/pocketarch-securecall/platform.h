// SPDX-License-Identifier: MIT
// What the service needs from outside its buses: libjami, the rules of phone numbers, the address
// book, and who a program that calls the service is. platform.cpp puts the real ones together
// (jami.cpp with its helper program, numbers.cpp, contacts.cpp, callers.cpp); the tests link stand-ins in their place
// (tests/telephony/c/securecall_fake_platform.cpp).
#pragma once

#include "callers.h"
#include "engine.h"

#include <gio/gio.h>

#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace securecall {

// What libjami reports, always on the service's main thread
struct JamiEvents {
    virtual ~JamiEvents() = default;
    // A Jami call this side placed has TLS with that device of that account
    virtual void jami_connected(const std::string& jami_call, const std::string& account,
                                const std::string& device) = 0;
    // A Jami call arrived, with the nonce its caller sent just before (none: not one of ours)
    virtual void jami_incoming(const std::string& jami_call, const std::string& account,
                               const std::string& device, const Nonce& nonce) = 0;
    virtual void jami_ended(const std::string& jami_call) = 0;
    // A message from that account over its connection (comparing symbols)
    virtual void jami_message(const std::string& account, const std::string& text) = 0;
};

class Jami {
public:
    virtual ~Jami() = default;
    // The account of this phone, made on the first call (libjami runs for it, then stops):
    // account id (40 hex digits) and device id (64 hex digits), empty if it failed
    virtual bool create(std::string& account, std::string& device) = 0;
    virtual void start(bool hide_ip) = 0;
    virtual void stop() = 0;
    // Sends the nonce to that account, then calls it (offered side)
    virtual void call(const std::string& account, const std::string& device, const Nonce& nonce,
                      bool relay_only) = 0;
    virtual void accept(const std::string& jami_call) = 0;
    virtual void hangup(const std::string& jami_call) = 0;
    // Gives up the call placed with that nonce, unless it stands already
    virtual void cancel(const Nonce& nonce) = 0;
    // text: lower-case letters, digits and spaces only
    virtual void message(const std::string& account, const std::string& text) = 0;
};

class Numbers {
public:
    virtual ~Numbers() = default;
    // E.164 if the number can be read as one (a national number in the phone's region), else as
    // given: emergency and short numbers stay what they are
    virtual std::string normalize(const std::string& number) = 0;
    virtual NumberKind kind(const std::string& number) = 0;
};

class Contacts {
public:
    virtual ~Contacts() = default;
    // Whether the number belongs to a contact. Never waits: done is called on the main thread, at
    // once or later, and exactly once
    virtual void has(const std::string& number, std::function<void(bool)> done) = 0;
};

struct Platform {
    std::unique_ptr<Jami> jami;
    std::unique_ptr<Numbers> numbers;
    std::unique_ptr<Contacts> contacts;
    std::unique_ptr<Callers> callers;
    std::function<std::int64_t()> now; // Unix seconds
};

// dir: the service's data directory (libjami keeps its account below it); session: the bus the
// callers are on
Platform make_platform(JamiEvents& events, const std::string& dir, GDBusConnection* session);

// libjami through its helper program (jami.cpp, jami-helper.cpp)
std::unique_ptr<Jami> make_jami(JamiEvents& events, const std::string& dir,
                                const std::string& program);

} // namespace securecall
