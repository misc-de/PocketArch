// SPDX-License-Identifier: MIT
// jami.cpp of pocketarch-securecall in a harness, with a stand-in for its helper program
// (test_securecall_jami.py). Commands on stdin, one per line, run in the main loop:
//   create | start hidden|open | stop | call ACCOUNT DEVICE NONCE relay|direct | accept ID |
//   hangup ID | cancel NONCE | message ACCOUNT TEXT | wait MS
// Prints the events libjami reports and the results of create.
#include "platform.h"

#include <glib.h>

#include <algorithm>
#include <csignal>
#include <iostream>
#include <sstream>

using namespace securecall;

namespace {

struct Print final : JamiEvents {
    void jami_connected(const std::string& id, const std::string& account,
                        const std::string& device) override
    {
        std::cout << "connected " << id << " " << account << " " << (device.empty() ? "-" : device) << std::endl;
    }
    void jami_incoming(const std::string& id, const std::string& account,
                       const std::string& device, const Nonce& nonce) override
    {
        std::cout << "incoming " << id << " " << account << " " << (device.empty() ? "-" : device)
                  << " " << hex(nonce.data(), nonce.size()) << std::endl;
    }
    void jami_ended(const std::string& id) override { std::cout << "ended " << id << std::endl; }
    void jami_message(const std::string& account, const std::string& text) override
    {
        std::cout << "message " << account << " [" << text << "]" << std::endl;
    }
};

Nonce parse(const std::string& s)
{
    Nonce n {};
    for (std::size_t i = 0; i < n.size() && 2 * i + 1 < s.size(); i++)
        n[i] = std::uint8_t(std::stoul(s.substr(2 * i, 2), nullptr, 16));
    return n;
}

void wait(int ms)
{
    gint64 end = g_get_monotonic_time() + gint64(ms) * 1000;
    while (g_get_monotonic_time() < end)
        g_main_context_iteration(nullptr, FALSE), g_usleep(1000);
}

} // namespace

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
}

int main(int argc, char** argv)
{
    std::signal(SIGPIPE, SIG_IGN);
    Print events;
    auto jami = make_jami(events, argc > 2 ? argv[2] : "/nonexistent", argv[1]);
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string cmd, a, b, c, d;
        in >> cmd >> a >> b >> c >> d;
        if (cmd == "create") {
            std::string account, device;
            bool ok = jami->create(account, device);
            std::cout << "create " << (ok ? "yes " + account + " " + device : std::string("no")) << std::endl;
        } else if (cmd == "start") {
            jami->start(a == "hidden");
        } else if (cmd == "stop") {
            jami->stop();
        } else if (cmd == "call") {
            jami->call(a, b, parse(c), d == "relay");
        } else if (cmd == "accept") {
            jami->accept(a);
        } else if (cmd == "cancel") {
            jami->cancel(parse(a));
        } else if (cmd == "hangup") {
            jami->hangup(a);
        } else if (cmd == "message") {
            jami->message(a, line.substr(std::min(line.size(), 9 + a.size())));
        } else if (cmd == "wait") {
            wait(std::stoi(a));
        }
    }
    wait(300);
    return 0;
}
