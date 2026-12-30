// SPDX-License-Identifier: MIT
// Stand-ins for what pocketarch-securecall needs besides its buses (platform.h), for the tests of
// the service (test_securecall_service.py). Built with service.cpp and main.cpp in place of
// platform.cpp, jami.cpp, numbers.cpp, contacts.cpp and callers.cpp.
//
// libjami prints what it is asked to do on stdout ("jami start relay", "jami call ACCOUNT DEVICE
// NONCE relay|direct", "jami accept ID", "jami hangup ID", "jami cancel NONCE", "jami message ACCOUNT TEXT",
// "jami stop", "jami create") and takes what it reports from stdin, one line each:
//   connected ID ACCOUNT DEVICE     incoming ID ACCOUNT DEVICE NONCE     ended ID
//   message ACCOUNT TEXT            a message for comparing symbols (rest of the line)
//   book NUMBER yes|no              the address book's answer (SECURECALL_FAKE_SLOW_BOOK)
//   caller NAME phone|file|settings  who has that unique name on the bus; anyone else is a stranger
//   answer callers                  the answers to those questions (SECURECALL_FAKE_SLOW_CALLERS)
//   advance SECONDS                 the clock moves on, the deadlines run
// SECURECALL_FAKE_IDENTITY="ACCOUNT DEVICE": what create() makes ("fail": nothing).
// Numbers: 0… is national in +49; +491… is mobile, other +… fixed, anything else special.
// SECURECALL_FAKE_CONTACTS: the contacts' numbers, separated by commas. SECURECALL_FAKE_SLOW_BOOK:
// the address book says "book asked NUMBER" and answers only when told. SECURECALL_FAKE_SLOW_CALLERS:
// who calls is not known before the test says so.
#include "platform.h"
#include "service.h"

#include <glib.h>

#include <algorithm>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <sstream>
#include <vector>

namespace securecall {

namespace {

std::int64_t offset = 0;

std::multimap<std::string, std::function<void(bool)>> book;
std::map<std::string, Caller> callers;
std::vector<std::function<void()>> asked_callers;

void say(const std::string& line)
{
    std::printf("%s\n", line.c_str());
    std::fflush(stdout);
}

class FakeJami final : public Jami {
public:
    explicit FakeJami(JamiEvents& events) : events_(events)
    {
        GIOChannel* in = g_io_channel_unix_new(0);
        g_io_add_watch(in, GIOCondition(G_IO_IN | G_IO_HUP), on_input, this);
        g_io_channel_unref(in);
    }

    bool create(std::string& account, std::string& device) override
    {
        say("jami create");
        const char* id = std::getenv("SECURECALL_FAKE_IDENTITY");
        if (!id || !std::strcmp(id, "fail"))
            return false;
        std::istringstream in(id);
        return bool(in >> account >> device);
    }
    void start(bool hide_ip) override { say(std::string("jami start ") + (hide_ip ? "hidden" : "open")); }
    void stop() override { say("jami stop"); }
    void call(const std::string& account, const std::string& device, const Nonce& nonce,
              bool relay_only) override
    {
        say("jami call " + account + " " + device + " " + hex(nonce.data(), nonce.size()) + " "
            + (relay_only ? "relay" : "direct"));
    }
    void accept(const std::string& id) override { say("jami accept " + id); }
    void hangup(const std::string& id) override { say("jami hangup " + id); }
    void cancel(const Nonce& n) override { say("jami cancel " + hex(n.data(), n.size())); }
    void message(const std::string& account, const std::string& text) override
    {
        say("jami message " + account + " " + text);
    }

private:
    static gboolean on_input(GIOChannel* ch, GIOCondition, gpointer self)
    {
        gchar* line = nullptr;
        // The test is done: stopped as systemd stops it
        if (g_io_channel_read_line(ch, &line, nullptr, nullptr, nullptr) != G_IO_STATUS_NORMAL) {
            std::raise(SIGTERM);
            return G_SOURCE_REMOVE;
        }
        static_cast<FakeJami*>(self)->command(line);
        g_free(line);
        return G_SOURCE_CONTINUE;
    }

    void command(const std::string& line)
    {
        std::istringstream in(line);
        std::string cmd, a, b, c, d;
        in >> cmd >> a >> b >> c >> d;
        if (cmd == "connected") {
            events_.jami_connected(a, b, c);
        } else if (cmd == "incoming") {
            Nonce n {};
            for (std::size_t i = 0; i < n.size() && 2 * i + 1 < d.size(); i++)
                n[i] = std::uint8_t(std::strtoul(d.substr(2 * i, 2).c_str(), nullptr, 16));
            events_.jami_incoming(a, b, c, n);
        } else if (cmd == "ended") {
            events_.jami_ended(a);
        } else if (cmd == "message") {
            std::string text = line.substr(std::min(line.size(), 9 + a.size()));
            while (!text.empty() && text.back() == '\n')
                text.pop_back();
            events_.jami_message(a, text);
        } else if (cmd == "book") {
            while (!book.empty()) {
                auto it = book.find(a);
                if (it == book.end())
                    break;
                auto done = std::move(it->second);
                book.erase(it);
                done(b == "yes");
            }
        } else if (cmd == "caller") {
            callers[a] = b == "phone"  ? Caller::Phone
                         : b == "file" ? Caller::PhoneByFile
                                       : Caller::Settings;
        } else if (cmd == "answer") {
            auto asked = std::move(asked_callers);
            asked_callers.clear();
            for (auto& answer : asked)
                answer();
        } else if (cmd == "advance") {
            offset += std::atoll(a.c_str());
            dynamic_cast<Service&>(events_).tick();
        }
        say("done " + cmd);
    }

    JamiEvents& events_;
};

class FakeNumbers final : public Numbers {
public:
    std::string normalize(const std::string& number) override
    {
        std::string n;
        for (char ch : number)
            if (ch != ' ')
                n += ch;
        if (n.size() > 1 && n[0] == '0')
            return "+49" + n.substr(1);
        return n;
    }
    NumberKind kind(const std::string& number) override
    {
        if (number.rfind("+491", 0) == 0)
            return NumberKind::Mobile;
        return number.rfind("+", 0) == 0 ? NumberKind::Fixed : NumberKind::Special;
    }
};

class FakeContacts final : public Contacts {
public:
    void has(const std::string& number, std::function<void(bool)> done) override
    {
        if (std::getenv("SECURECALL_FAKE_SLOW_BOOK")) {
            say("book asked " + number);
            book.emplace(number, std::move(done));
        } else {
            done(known(number));
        }
    }

private:
    static bool known(const std::string& number)
    {
        const char* list = std::getenv("SECURECALL_FAKE_CONTACTS");
        if (!list)
            return false;
        std::istringstream in(list);
        std::string n;
        while (std::getline(in, n, ','))
            if (n == number)
                return true;
        return false;
    }
};

class FakeCallers final : public Callers {
public:
    void ask(const std::string& sender, std::function<void(Caller)> done) override
    {
        auto answer = [sender, done = std::move(done)] {
            auto it = callers.find(sender);
            done(it == callers.end() ? Caller::Other : it->second);
        };
        if (std::getenv("SECURECALL_FAKE_SLOW_CALLERS"))
            asked_callers.push_back(answer);
        else
            answer();
    }
};

} // namespace

Platform make_platform(JamiEvents& events, const std::string&, GDBusConnection*)
{
    Platform p;
    p.jami = std::make_unique<FakeJami>(events);
    p.numbers = std::make_unique<FakeNumbers>();
    p.contacts = std::make_unique<FakeContacts>();
    p.callers = std::make_unique<FakeCallers>();
    // A fixed start, so that the offers' times are known to the test
    p.now = [] { return std::int64_t(1797675961) + offset; };
    return p;
}

} // namespace securecall
