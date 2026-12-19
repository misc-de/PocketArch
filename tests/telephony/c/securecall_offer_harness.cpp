// pocketarch-securecall: the offer SMS (offer.cpp) and the gate in front of it (guard.cpp) as
// built. Commands on stdin, one per line, one answer line each:
//
//   encode TYPE NONCE TIME ACCOUNT DEVICE FLAGS   the 77 bytes as hex (ids in hex)
//   decode HEX                                    the fields, or "none"
//   check NUMBER NOW HEX                          the gate's verdict for this SMS at NOW
//   remembered                                    numbers and nonces the gate keeps
//
// HEX "-" stands for no bytes at all.
#include "guard.h"
#include "offer.h"

#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

using namespace securecall;

static std::vector<std::uint8_t> unhex(const std::string& s)
{
    std::vector<std::uint8_t> out;
    if (s == "-")
        return out;
    for (std::size_t i = 0; i + 1 < s.size(); i += 2)
        out.push_back(std::uint8_t(std::stoul(s.substr(i, 2), nullptr, 16)));
    return out;
}

template<typename C>
static std::string hex(const C& bytes)
{
    std::string out;
    char b[3];
    for (auto c : bytes) {
        std::snprintf(b, sizeof b, "%02x", unsigned(c));
        out += b;
    }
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

int main()
{
    Guard guard;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string cmd;
        in >> cmd;
        if (cmd == "encode") {
            Offer o;
            unsigned type, flags;
            std::string nonce, account, device;
            in >> type >> nonce >> o.time >> account >> device >> flags;
            o.type = OfferType(type);
            o.nonce = fixed<16>(nonce);
            o.account = fixed<20>(account);
            o.device = fixed<32>(device);
            o.flags = std::uint8_t(flags);
            std::cout << hex(encode(o)) << "\n";
        } else if (cmd == "decode") {
            std::string h;
            in >> h;
            auto bytes = unhex(h);
            auto o = decode(bytes.empty() ? nullptr : bytes.data(), bytes.size());
            if (!o)
                std::cout << "none\n";
            else
                std::cout << "type " << unsigned(o->type) << " nonce " << hex(o->nonce) << " time "
                          << o->time << " account " << hex(o->account) << " device "
                          << hex(o->device) << " flags " << unsigned(o->flags) << "\n";
        } else if (cmd == "check") {
            std::string number, h;
            long long now;
            in >> number >> now >> h;
            auto bytes = unhex(h);
            Offer o;
            auto v = guard.check(number, bytes.data(), bytes.size(), now, &o);
            std::cout << verdict_name(v);
            if (v == Verdict::Accepted)
                std::cout << " nonce " << hex(o.nonce);
            std::cout << "\n";
        } else if (cmd == "remembered") {
            std::cout << guard.numbers_remembered() << " numbers " << guard.nonces_remembered()
                      << " nonces\n";
        } else {
            std::cout << "unknown\n";
        }
        std::cout.flush();
    }
    return 0;
}
