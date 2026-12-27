// SPDX-License-Identifier: MIT
// Who calls org.pocketarch.SecureCall1. The session bus is open to every program of the person, so
// the service asks the bus daemon who is behind each call before it does or tells anything
// (doc/encrypted-calls.md, "Who may call it"):
// - Phone (GNOME Calls) by its AppArmor label, as the bus got it when the program connected, and only
//   in enforce mode, which keeps every other code out of it. With its profile on Learning or Off its
//   program file is known still: enough to hang up, so that no encrypted call goes on after Phone
//   ended it, and to nothing else;
// - Settings by its program file, as it has no label (as plinius-appaccessd knows it).
#pragma once

#include <gio/gio.h>

#include <functional>
#include <memory>
#include <string>

namespace securecall {

enum class Caller { Other, Phone, PhoneByFile, Settings };

class Callers {
public:
    virtual ~Callers() = default;
    // Who has that unique name on the session bus: done is called on the main thread, exactly once
    virtual void ask(const std::string& sender, std::function<void(Caller)> done) = 0;
};

// label: LinuxSecurityLabel of the connection, "NAME (enforce)", empty without one; program: the
// target of /proc/PID/exe, empty if it cannot be read
Caller caller_of(const std::string& label, const std::string& program);

// Through GetConnectionCredentials of the bus daemon
std::unique_ptr<Callers> make_callers(GDBusConnection* session);

} // namespace securecall
